"""Erkennung des Namensschemas von Segment-URLs.

Aus den in einer Media-Playlist sichtbaren Segment-URLs wird ein
SegmentTemplate abgeleitet. Nummernbasis ist die monotone HLS
MEDIA-SEQUENCE; jede variable Zahlengruppe der URL wird als Funktion
davon klassifiziert:

  affine  v = n + base                       (einfacher Durchzähler)
  ring    v = ((n + offset) % M) + base      (umlaufender Dateizähler,
                                              z.B. SWR: 1..2000)
  div     v = ((n + offset) // D) + base     (Blockordner, z.B. 00100)

Damit lassen sich URLs für Segmente berechnen, die nicht (mehr) in der
Playlist stehen, Grundlage für Rückwärts-Probing und Backfill.
"""

from __future__ import annotations

import logging
import re
import statistics
from urllib.parse import urlsplit, urlunsplit

from ..hls.playlist import MediaPlaylistInfo, SegmentInfo
from ..models import SegmentTemplate, UrlField

log = logging.getLogger(__name__)

DIGIT_RUN = re.compile(r'\d+')
DIV_CANDIDATES = (50, 100, 200, 500, 1000, 2000)
MIN_SAMPLES = 3


class SchemaNotRecognized(Exception):
    """Segment-URLs folgen keinem erkennbaren Nummernschema."""


def _tokenize(path: str) -> tuple[list[str], list[str]]:
    """Zerlegt einen URL-Pfad in Literale und Ziffernläufe."""
    runs = list(DIGIT_RUN.finditer(path))
    literals = []
    prev_end = 0
    for m in runs:
        literals.append(path[prev_end : m.start()])
        prev_end = m.end()
    literals.append(path[prev_end:])
    return literals, [m.group() for m in runs]


def _column_width(strs: list[str]) -> int:
    """Feldbreite: nur als zero-padded werten, wenn eine führende Null
    beobachtet wurde, sonst unpadded formatieren."""
    widths = {len(s) for s in strs}
    if len(widths) == 1 and any(s.startswith('0') and len(s) > 1 for s in strs):
        return widths.pop()
    return 1


def _fit_affine(ns: list[int], vals: list[int]) -> UrlField | None:
    base = vals[0] - ns[0]
    if all(v - n == base for n, v in zip(ns, vals, strict=True)):
        return UrlField(kind='affine', width=1, base=base)
    return None


def _fit_ring(ns: list[int], vals: list[int]) -> UrlField | None:
    """Umlaufender Zähler: erfordert mindestens einen sichtbaren Umlauf."""
    moduli = set()
    for j in range(len(vals) - 1):
        d = vals[j + 1] - vals[j]
        if d == 1:
            continue
        if d >= 0:  # nur Rücksprünge sind gültige Umläufe
            return None
        moduli.add(vals[j] - vals[j + 1] + 1)  # Rücksprung um m-1 => m >= 2
    if len(moduli) != 1:
        return None
    m = moduli.pop()
    # Der Basiswert ist der kleinste beobachtete Wert: ein sichtbarer Umlauf
    # durchläuft die Basis zwangsläufig.
    b = min(vals)
    a = (vals[0] - b - ns[0]) % m
    if all(((n + a) % m) + b == v for n, v in zip(ns, vals, strict=True)):
        return UrlField(kind='ring', width=1, offset=a, modulus=m, base=b)
    return None


def _fit_div(
    ns: list[int], vals: list[int], moduli: list[int], offsets: list[int]
) -> UrlField | None:
    """Blockordner: ganzzahlige Division. Kandidaten-Divisoren stammen aus
    erkannten Ring-Moduli plus üblichen Blockgrößen."""
    for d in [*moduli, *DIV_CANDIDATES]:
        for a in [*offsets, 0, -1, 1]:
            base = vals[0] - (ns[0] + a) // d
            if all((n + a) // d + base == v for n, v in zip(ns, vals, strict=True)):
                return UrlField(kind='div', width=1, offset=a, modulus=d, base=base)
    return None


def detect_template(media: MediaPlaylistInfo) -> SegmentTemplate:
    """Leitet aus einer Media-Playlist das URL-Template ab.

    Raises SchemaNotRecognized, wenn kein konsistentes Schema gefunden wird -
    dann sind Rückwärts-Probing und Backfill für diesen Stream nicht möglich.
    """
    segments: list[SegmentInfo] = media.segments
    if len(segments) < MIN_SAMPLES:
        raise SchemaNotRecognized('Zu wenige Segmente in der Playlist')
    ns = [media.media_sequence + i for i in range(len(segments))]

    splits = [urlsplit(s.url) for s in segments]
    bases = [urlunsplit((sp.scheme, sp.netloc, sp.path, '', '')) for sp in splits]
    query = splits[-1].query  # bei Token-Queries die aktuellste verwenden

    tokenized = [_tokenize(base) for base in bases]
    literals0, runs0 = tokenized[0]
    for literals, runs in tokenized[1:]:
        if literals != literals0 or len(runs) != len(runs0):
            raise SchemaNotRecognized('Segment-URLs haben unterschiedliche Struktur')

    n_cols = len(runs0)
    columns = [[tok[1][i] for tok in tokenized] for i in range(n_cols)]

    # Pass 1: Konstanten, affine Zähler, Ring-Zähler
    fields: dict[int, UrlField] = {}
    ring_moduli: list[int] = []
    ring_offsets: list[int] = []
    unresolved: list[int] = []
    for i in range(n_cols):
        vals = [int(s) for s in columns[i]]
        if all(v == vals[0] for v in vals):
            continue  # Konstante bleibt Literal
        field = _fit_affine(ns, vals) or _fit_ring(ns, vals)
        if field is None:
            unresolved.append(i)
            continue
        field.width = _column_width(columns[i])
        fields[i] = field
        if field.kind == 'ring':
            assert field.modulus
            ring_moduli.append(field.modulus)
            ring_offsets.append(field.offset)

    # Pass 2: Blockordner (Division), nutzt die Ring-Parameter als Kandidaten
    for i in unresolved:
        vals = [int(s) for s in columns[i]]
        field = _fit_div(ns, vals, ring_moduli, ring_offsets)
        if field is None:
            raise SchemaNotRecognized(f'Zahlengruppe {columns[i][:3]}... nicht klassifizierbar')
        field.width = _column_width(columns[i])
        fields[i] = field

    if not any(f.kind in ('affine', 'ring') for f in fields.values()):
        raise SchemaNotRecognized('Keine fortlaufende Segmentnummer gefunden')

    # Template zusammensetzen; Felder in URL-Reihenfolge nummerieren
    ordered = sorted(fields)
    parts: list[str] = []
    for i in range(n_cols):
        parts.append(literals0[i])
        if i in fields:
            parts.append('{%d}' % ordered.index(i))
        else:
            parts.append(columns[i][0])
    parts.append(literals0[-1])

    # Zeitanker: erstes Segment mit PROGRAM-DATE-TIME
    ref_n, ref_time = ns[0], None
    for seg, n in zip(segments, ns, strict=True):
        if seg.program_date_time is not None:
            ref_n, ref_time = n, seg.program_date_time
            break

    durations = [s.duration for s in segments if s.duration]
    tpl = SegmentTemplate(
        template=''.join(parts),
        fields=[fields[i] for i in ordered],
        query=query,
        seg_duration=statistics.median(durations) if durations else 6.0,
        ref_n=ref_n,
        ref_time=ref_time,
        media_playlist_url=media.url,
    )

    # Validierung: Template muss alle sichtbaren URLs exakt reproduzieren
    for base, n, sp in zip(bases, ns, splits, strict=True):
        rebuilt = tpl.url_for(n)
        expected = base + ('?' + sp.query if sp.query else '')
        if sp.query != query:
            # abweichende (rotierende) Tokens: nur Pfad vergleichen
            rebuilt = rebuilt.split('?')[0]
            expected = base
        if rebuilt != expected:
            raise SchemaNotRecognized(f'Template reproduziert URL nicht: {rebuilt} != {expected}')

    log.debug('Template erkannt: %s (Felder: %s)', tpl.template, tpl.fields)
    return tpl
