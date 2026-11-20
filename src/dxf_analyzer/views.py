"""Grupowanie segmentów w rzuty, wykrywanie ramki, tabelki, izometrii i adnotacji.

Heurystyka:
1. Segmenty, które się stykają/przecinają (z tolerancją), tworzą grupę – wymiar
   elementu wynika z obwiedni całej grupy, a nie z pojedynczej linii.
2. Dla każdej grupy budujemy zamknięte obszary (polygonize). Obwiednia rzutu to
   obwiednia tych obszarów – linie wiszące (odnośniki, rozbite wymiary, osie)
   jej nie powiększają. Grupa bez zamkniętego obszaru to adnotacja.
3. Ramki zdejmujemy iteracyjnie od zewnątrz (rysunki mają często ramkę
   podwójną: linia formatu + ramka ze strefami). Ramka = grupa z linii
   poziomych/pionowych obejmująca resztę rysunku.
4. Tabelka rysunkowa = siatka komórek przylegająca do ramki.
5. Grupy leżące wewnątrz zamkniętego obszaru innej grupy (otwory, wycięcia,
   napisy wewnątrz konturu) są do niej dołączane.
6. Widoki aksonometryczne (izometria/dimetria) rozpoznajemy po tym, że prawie
   nie mają krawędzi poziomych, a krawędzie ukośne skupiają się w kilku
   kierunkach. Ramka wokół takiego widoku jest pomijana razem z nim.
7. Grupy dużo mniejsze od największego rzutu to adnotacje (symbole, napisy).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from shapely import STRtree, line_merge, polygonize, union_all
from shapely.geometry import LineString, Point, Polygon, box
from shapely.prepared import prep

from .models import BBox, Segment, View


@dataclass
class GroupingOptions:
    # tolerancja styku jako ułamek przekątnej całego rysunku
    touch_tolerance_ratio: float = 1e-4
    # tolerancja bezwzględna (jednostki rysunku) – nadpisuje względną; PDF: łuki aproksymowane z luzem
    touch_tolerance: float | None = None
    # grupa mniejsza niż ten ułamek największego rzutu -> adnotacja
    annotation_size_ratio: float = 0.10
    # udział długości krawędzi poziomych/pionowych w ramce
    frame_axis_aligned_ratio: float = 0.9
    # izometria: max udział krawędzi poziomych i min skupienie kierunków ukośnych
    iso_max_horizontal_ratio: float = 0.08
    iso_min_oblique_ratio: float = 0.5


@dataclass
class _Cluster:
    ids: list[int]
    seg_bbox: BBox
    faces: list[Polygon]
    horizontal: float = 0.0  # długość krawędzi poziomych
    vertical: float = 0.0
    oblique_top: float = 0.0  # długość ukośnych w 2 dominujących kierunkach
    total: float = 0.0
    iso: bool = False
    rect_border: bool = False  # krawędzie obwiedni pokryte liniami (obramowanie)
    children: list[_Cluster] = field(default_factory=list)

    @property
    def contour_bbox(self) -> BBox | None:
        if not self.faces:
            return None
        b = np.array([f.bounds for f in self.faces])
        return BBox(b[:, 0].min(), b[:, 1].min(), b[:, 2].max(), b[:, 3].max())

    @property
    def bbox(self) -> BBox:
        return self.contour_bbox or self.seg_bbox

    @property
    def aligned_ratio(self) -> float:
        return (self.horizontal + self.vertical) / self.total if self.total else 0.0

    def all_ids(self) -> list[int]:
        out = list(self.ids)
        for c in self.children:
            out.extend(c.all_ids())
        return out


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, a: int) -> int:
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _bbox_of(segments: list[Segment], ids: list[int]) -> BBox:
    pts = np.concatenate([np.asarray(segments[i].points) for i in ids])
    return BBox(*pts.min(axis=0), *pts.max(axis=0))


def _geometry(seg: Segment):
    return LineString(seg.points) if len(set(seg.points)) > 1 else Point(seg.points[0])


def _snap_endpoints(lines: list[LineString], tol: float) -> list[LineString]:
    """Skleja końce odcinków leżące bliżej niż ``tol`` (eksporty CAD mają mikroszczeliny).

    Współrzędne zastępowane są istniejącym punktem z grupy, więc nie tracimy dokładności.
    """
    coords = [np.asarray(ln.coords) for ln in lines]
    ends = np.array([c[k] for c in coords for k in (0, -1)])
    tree = STRtree([Point(p) for p in ends])
    left, right = tree.query([Point(p) for p in ends], predicate="dwithin", distance=tol)
    uf = _UnionFind(len(ends))
    for a, b in zip(left, right, strict=True):
        if a != b:
            uf.union(int(a), int(b))
    out = []
    for i, c in enumerate(coords):
        c = c.copy()
        c[0] = ends[uf.find(2 * i)]
        c[-1] = ends[uf.find(2 * i + 1)]
        if len(c) > 2 or not np.array_equal(c[0], c[-1]):
            out.append(LineString(c))
    return out


def _faces(geoms: list, tol: float) -> list[Polygon]:
    """Zamknięte obszary tworzone przez linie grupy."""
    lines = [g for g in geoms if isinstance(g, LineString)]
    if not lines:
        return []
    noded = union_all(np.asarray(_snap_endpoints(lines, tol), dtype=object))
    parts = getattr(noded, "geoms", [noded])
    return [p for p in polygonize(list(parts)).geoms if p.area > (tol * 10) ** 2]


def _direction_from(boundary, shared, p: Point, tol: float) -> np.ndarray | None:
    """Kierunek, w którym brzeg ``boundary`` odchodzi od punktu ``p`` poza wspólną krawędzią."""
    rest = boundary.difference(shared.buffer(tol * 2))
    pieces = getattr(rest, "geoms", [rest])
    best, best_d = None, tol * 6
    for piece in pieces:
        if piece.is_empty or piece.geom_type != "LineString":
            continue
        for start, sign in ((0.0, 1.0), (piece.length, -1.0)):
            q = piece.interpolate(start)
            d = q.distance(p)
            if d < best_d:
                step = min(piece.length, tol * 20)
                r = piece.interpolate(start + sign * step)
                best, best_d = np.array([r.x - p.x, r.y - p.y]), d
    if best is None or not np.hypot(*best):
        return None
    return best / np.hypot(*best)


def _extends_contour(region, f: Polygon, tol: float) -> bool:
    """Czy obszar ``f`` przedłuża kontur (końcówka ramienia, odgięcie, wypełnienie fazy).

    Przy przedłużeniu boki ``f`` są dalszym ciągiem krawędzi konturu – na obu końcach
    wspólnego odcinka brzegi ``f`` i konturu biegną w przeciwnych kierunkach (180°).
    Odnośnik/chorągiewka dostawiona do krawędzi stoi do niej pod kątem.
    """
    shared = f.boundary.intersection(region.boundary)
    if shared.length <= tol * 10:
        return False
    if shared.length >= 0.35 * f.length:  # przylega długim bokiem (pas fazy, odgięcie)
        return True
    merged = line_merge(shared) if shared.geom_type == "MultiLineString" else shared
    if merged.geom_type != "LineString":
        return False
    for p in (Point(merged.coords[0]), Point(merged.coords[-1])):
        df = _direction_from(f.boundary, merged, p, tol)
        dr = _direction_from(region.boundary, merged, p, tol)
        if df is None or dr is None or float(df @ dr) > -0.94:  # > ~160° między nimi
            return False
    return True


def _main_faces(faces: list[Polygon], tol: float) -> list[Polygon]:
    """Obszary tworzące kontur elementu.

    Zaczynamy od największego obszaru i dołączamy kolejne, jeśli są duże, leżą w obecnej
    obwiedni albo przedłużają kontur (odgięcie za linią gięcia, końcówka ramienia).
    Pomijane są małe obszary dotykające konturu punktowo (symbole przecinające kontur)
    lub doklejone do środka krawędzi (odnośniki).
    """
    if len(faces) <= 1:
        return faces
    faces = sorted(faces, key=lambda f: f.area, reverse=True)
    accepted, rest = [faces[0]], faces[1:]
    big = faces[0].area * 0.05
    changed = True
    while changed and rest:
        changed = False
        region = union_all(accepted)
        bounds = region.bounds
        for f in list(rest):
            fb = f.bounds
            within = (
                fb[0] >= bounds[0] - tol
                and fb[1] >= bounds[1] - tol
                and fb[2] <= bounds[2] + tol
                and fb[3] <= bounds[3] + tol
            )
            if f.area >= big or within or _extends_contour(region, f, tol):
                accepted.append(f)
                rest.remove(f)
                changed = True
                break  # obszar się zmienił – przelicz
    return accepted


def _edge_stats(c: _Cluster, segments: list[Segment], options: GroupingOptions) -> None:
    pts_list = [np.asarray(segments[i].points) for i in c.ids]
    d = np.concatenate([np.diff(p, axis=0) for p in pts_list if len(p) > 1]) if pts_list else np.empty((0, 2))
    if not len(d):
        return
    length = np.hypot(d[:, 0], d[:, 1])
    diag = float(np.hypot(c.seg_bbox.width, c.seg_bbox.height)) or 1.0
    keep = length >= diag * 0.01  # krótkie odcinki to spłaszczone łuki
    d, length = d[keep], length[keep]
    c.total = float(length.sum())
    if not c.total:
        return
    starts = np.concatenate([p[:-1] for p in pts_list if len(p) > 1])[keep]
    c.rect_border = _covers_bbox_sides(starts, d, c.seg_bbox)
    ang = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 180.0
    horiz = (ang < 1.0) | (ang > 179.0)
    vert = np.abs(ang - 90.0) < 1.0
    c.horizontal = float(length[horiz].sum())
    c.vertical = float(length[vert].sum())
    obl = ~(horiz | vert)
    if obl.any():
        hist, _ = np.histogram(ang[obl], bins=36, range=(0, 180), weights=length[obl])
        c.oblique_top = float(np.sort(hist)[-2:].sum())
    c.iso = (
        c.total > 0
        and c.horizontal / c.total <= options.iso_max_horizontal_ratio
        and c.oblique_top / c.total >= options.iso_min_oblique_ratio
    )


def _covers_bbox_sides(starts: np.ndarray, d: np.ndarray, bb: BBox, coverage: float = 0.6) -> bool:
    """Czy wszystkie cztery boki obwiedni są w większości narysowane (prostokątne obramowanie)."""
    if bb.width <= 0 or bb.height <= 0:
        return False
    eps = max(bb.width, bb.height) * 1e-4
    ends = starts + d
    horiz = np.abs(d[:, 1]) <= eps
    vert = np.abs(d[:, 0]) <= eps
    for y in (bb.min_y, bb.max_y):
        on = horiz & (np.abs(starts[:, 1] - y) <= eps)
        if np.abs(d[on, 0]).sum() < coverage * bb.width:
            return False
    for x in (bb.min_x, bb.max_x):
        on = vert & (np.abs(starts[:, 0] - x) <= eps) & (np.abs(ends[:, 0] - x) <= eps)
        if np.abs(d[on, 1]).sum() < coverage * bb.height:
            return False
    return True


def _is_frame(c: _Cluster, others: list[_Cluster], tol: float, options: GroupingOptions) -> bool:
    if not others or not (c.aligned_ratio >= options.frame_axis_aligned_ratio or c.rect_border):
        return False
    # poza ramką wewnętrzną mogą leżeć tylko drobiazgi: znaczniki stref, linie cięcia, napisy
    limit = max(c.seg_bbox.width, c.seg_bbox.height) * 0.05
    return all(
        c.seg_bbox.contains(o.seg_bbox, tol) or max(o.seg_bbox.width, o.seg_bbox.height) <= limit
        for o in others
    )


def _is_plain_rect(c: _Cluster) -> bool:
    """Pojedynczy prostokąt (punkty pośrednie na bokach nie przeszkadzają)."""
    if len(c.faces) != 1 or c.aligned_ratio <= 0.98:
        return False
    f = c.faces[0]
    eps = max(c.bbox.width, c.bbox.height) * 1e-3
    return len(f.simplify(eps).exterior.coords) <= 5 and f.area >= 0.98 * c.bbox.area


def _is_text_box(c: _Cluster, open_bits: list[BBox], max_dim: float) -> bool:
    """Ramka wokół napisu rozbitego na linie (np. „SK45°”): mały prostokąt z literami w środku.

    Litery bez zamkniętego obszaru (S, K, łamane) zostają osobnymi grupami bez konturu –
    jeśli co najmniej dwie takie leżą wewnątrz małego prostokąta, to jest opis, nie rzut.
    """
    if not _is_plain_rect(c) or max(c.bbox.width, c.bbox.height) > max_dim * 0.3:
        return False
    return sum(c.bbox.contains(b) for b in open_bits) >= 2


def _exploded_dimension_ids(segments: list[Segment], diag: float, tol: float) -> set[int]:
    """Rozbite wymiary i odnośniki: prosty odcinek zakończony grotem strzałki (mały trójkąt).

    Linie wymiarowe razem z liniami pomocniczymi i konturem tworzą zamknięte pola, które
    powiększałyby rzut. Usuwamy linię wymiarową i jej groty – linie pomocnicze zostają „wiszące”
    i nie zamykają już żadnego pola.
    """
    arrows: list[tuple[int, np.ndarray, np.ndarray]] = []  # (id, punkt styku z linią, kierunek grotu)
    max_size = diag * 0.01
    for i, s in enumerate(segments):
        p = np.asarray(s.points, dtype=float)
        if len(p) != 4 or np.hypot(*(p[0] - p[-1])) > tol:
            continue
        a, b, c = p[:3]
        if np.ptp(p, axis=0).max() > max_size:
            continue
        sides = [np.hypot(*(b - c)), np.hypot(*(c - a)), np.hypot(*(a - b))]  # naprzeciw a, b, c
        k = int(np.argmin(sides))
        others = [sides[j] for j in range(3) if j != k]
        # grot: wąski trójkąt równoramienny, wierzchołek naprzeciw najkrótszego boku
        if sides[k] < 1e-9 or sides[k] > 0.8 * min(others) or abs(others[0] - others[1]) > 0.1 * max(others):
            continue
        tip = (a, b, c)[k]
        base_mid = sum((a, b, c)[j] for j in range(3) if j != k) / 2
        axis = tip - base_mid
        axis /= np.hypot(*axis)
        # linia wymiarowa kończy się w czubku grotu albo w środku jego podstawy
        arrows.append((i, tip, axis))
        arrows.append((i, base_mid, axis))
    if not arrows:
        return set()

    tips = np.array([t for _, t, _ in arrows])
    out: set[int] = set()
    for i, s in enumerate(segments):
        p = np.asarray(s.points, dtype=float)
        if len(p) != 2:
            continue
        d = p[1] - p[0]
        length = np.hypot(*d)
        if length < max_size:
            continue
        d /= length
        for end in (p[0], p[1]):
            near = np.flatnonzero(np.hypot(*(tips - end).T) <= tol * 5)
            for j in near:
                arrow_id, _, axis = arrows[j]
                # grot leży na linii i wskazuje wzdłuż niej (na zewnątrz lub do środka)
                if abs(float(np.dot(axis, d))) > 0.95:
                    out.update((i, arrow_id))
                    break
    return out


def _merge_broken_views(views: list[View], warnings: list[str]) -> list[View]:
    """Łączy połówki rzutu przerwanego (linia urwania): ta sama wysokość/szerokość, wąska szczelina."""
    merged = True
    while merged:
        merged = False
        for a in views:
            for b in views:
                if a is b:
                    continue
                for axis in (0, 1):
                    lo_a, hi_a = (a.bbox.min_x, a.bbox.max_x) if axis == 0 else (a.bbox.min_y, a.bbox.max_y)
                    lo_b, hi_b = (b.bbox.min_x, b.bbox.max_x) if axis == 0 else (b.bbox.min_y, b.bbox.max_y)
                    o_a = (a.bbox.min_y, a.bbox.max_y) if axis == 0 else (a.bbox.min_x, a.bbox.max_x)
                    o_b = (b.bbox.min_y, b.bbox.max_y) if axis == 0 else (b.bbox.min_x, b.bbox.max_x)
                    gap = lo_b - hi_a
                    span = max(o_a[1] - o_a[0], o_b[1] - o_b[0])
                    same_extent = abs(o_a[0] - o_b[0]) <= 0.02 * span and abs(o_a[1] - o_b[1]) <= 0.02 * span
                    if same_extent and 0 <= gap <= 0.015 * (hi_b - lo_a):
                        a.bbox = a.bbox.union(b.bbox)
                        a.segment_ids = sorted(set(a.segment_ids) | set(b.segment_ids))
                        views.remove(b)
                        warnings.append(
                            "Rzut przerwany (linia urwania) – długość z rysunku może nie być rzeczywista"
                        )
                        merged = True
                        break
                if merged:
                    break
            if merged:
                break
    return views


def group_views(
    segments: list[Segment], options: GroupingOptions | None = None
) -> tuple[list[View], list[str]]:
    options = options or GroupingOptions()
    warnings: list[str] = []
    if not segments:
        return [], ["Brak geometrii do analizy"]

    total = _bbox_of(segments, list(range(len(segments))))
    diag = float(np.hypot(total.width, total.height)) or 1.0
    tol = options.touch_tolerance
    if tol is None:
        tol = diag * options.touch_tolerance_ratio

    # 0. rozbite wymiary (linia + groty) – poza grupowaniem
    dim_ids = _exploded_dimension_ids(segments, diag, tol)

    # 1. spójne składowe po styku
    geoms = [_geometry(s) for s in segments]
    tree = STRtree(geoms)
    uf = _UnionFind(len(segments))
    left, right = tree.query(geoms, predicate="dwithin", distance=tol)
    for a, b in zip(left, right, strict=True):
        if a != b and int(a) not in dim_ids and int(b) not in dim_ids:
            uf.union(int(a), int(b))
    groups: dict[int, list[int]] = {}
    for i in range(len(segments)):
        if i not in dim_ids:
            groups.setdefault(uf.find(i), []).append(i)

    clusters: list[_Cluster] = []
    for ids in groups.values():
        faces = _main_faces(_faces([geoms[i] for i in ids], tol), tol)
        c = _Cluster(ids=ids, seg_bbox=_bbox_of(segments, ids), faces=faces)
        _edge_stats(c, segments, options)
        clusters.append(c)
    clusters.sort(key=lambda c: c.seg_bbox.area, reverse=True)

    ignored: list[tuple[_Cluster, str]] = []

    # 2. ramki – iteracyjnie od zewnątrz
    frame: _Cluster | None = None
    while len(clusters) > 1 and _is_frame(clusters[0], clusters[1:], tol, options):
        cand = clusters[0]
        # pojedynczy prostokąt z kilkoma grupami w środku to może być płyta z otworami –
        # uznajemy go za ramkę tylko, gdy w środku jest też kolejna ramka albo dużo elementów
        if (
            len(cand.faces) < 2
            and len(clusters) < 12
            and not (len(clusters) > 2 and _is_frame(clusters[1], clusters[2:], tol, options))
        ):
            break
        frame = clusters.pop(0)
        ignored.append((frame, "frame"))
        rest = [o for o in clusters if not frame.seg_bbox.contains(o.seg_bbox, tol)]
        for o in rest:
            clusters.remove(o)
            ignored.append((o, "annotation"))
    if frame is None:
        warnings.append("Nie wykryto ramki rysunku")

    # 3. tabelka: siatka komórek przy krawędzi ramki
    if frame is not None:
        fb, margin = frame.seg_bbox, diag * 0.01
        for c in list(clusters):
            bb = c.seg_bbox
            touches = (
                abs(bb.max_x - fb.max_x) <= margin
                or abs(bb.min_y - fb.min_y) <= margin
                or abs(bb.min_x - fb.min_x) <= margin
                or abs(bb.max_y - fb.max_y) <= margin
            )
            if touches and len(c.faces) >= 4 and c.aligned_ratio >= 0.95:
                clusters.remove(c)
                ignored.append((c, "annotation"))

        # zawartość komórek tabelki (logo, napisy rozbite na linie) – wszystko, co leży
        # w obszarze ramki innym niż pole rysunku (największy obszar)
        grids = [c for c, role in ignored if role == "annotation" and c.aligned_ratio >= 0.95]
        max_cell = frame.seg_bbox.area * 0.03  # duże pola ramki to panele na rzuty, nie komórki
        cells = sorted(frame.faces, key=lambda f: f.area, reverse=True)[1:] + [
            f for g in grids for f in g.faces
        ]
        cells = [f for f in cells if f.area <= max_cell]
        if cells:
            cell_area = prep(union_all(cells).buffer(tol))
            for c in list(clusters):
                if cell_area.covers(box(*_bounds(c.seg_bbox))):
                    clusters.remove(c)
                    ignored.append((c, "annotation"))

    # 4. grupy bez zamkniętego obszaru -> adnotacje
    for c in [c for c in clusters if not c.faces]:
        clusters.remove(c)
        ignored.append((c, "annotation"))

    # 5. zagnieżdżanie: grupa wewnątrz obszaru innej grupy staje się jej częścią
    clusters.sort(key=lambda c: c.bbox.area, reverse=True)
    top: list[tuple[_Cluster, object]] = []  # (grupa, przygotowany obszar)
    for c in clusters:
        probe = box(*_bounds(c.bbox)).buffer(-tol) if min(c.bbox.width, c.bbox.height) > 2 * tol else None
        target = probe if probe is not None and not probe.is_empty else Point(_center(c.bbox))
        parent = next((p for p, area in top if p.bbox.contains(c.bbox, tol) and area.covers(target)), None)
        if parent is not None:
            parent.children.append(c)
        else:
            top.append((c, prep(union_all(c.faces).buffer(tol))))

    # 6. izometria (także w ramce-prostokącie wokół widoku)
    views_c: list[_Cluster] = []
    for c, _ in top:
        if c.iso or (_is_plain_rect(c) and any(ch.iso for ch in c.children)):
            ignored.append((c, "isometric"))
        else:
            views_c.append(c)

    # 7. małe grupy -> adnotacje
    max_dim = max((max(c.bbox.width, c.bbox.height) for c in views_c), default=0.0)
    views: list[View] = []
    open_bits = [c.seg_bbox for c, role in ignored if role == "annotation" and not c.faces]
    for c in views_c:
        if max(c.bbox.width, c.bbox.height) < max_dim * options.annotation_size_ratio or _is_text_box(
            c, open_bits, max_dim
        ):
            ignored.append((c, "annotation"))
        else:
            views.append(View(id=0, bbox=c.bbox, segment_ids=sorted(c.all_ids()), role="view"))

    if not views:
        cands = [c for c, role in ignored if role == "annotation"]
        if cands:
            c = max(cands, key=lambda c: c.seg_bbox.area)
            ignored = [(o, r) for o, r in ignored if o is not c]
            views.append(View(id=0, bbox=c.bbox, segment_ids=sorted(c.all_ids()), role="view"))
            warnings.append("Nie znaleziono rzutu z zamkniętym konturem – użyto największej grupy linii")

    views = _merge_broken_views(views, warnings)
    views.sort(key=lambda v: (-v.bbox.max_y, v.bbox.min_x))  # od lewej-górnej
    if dim_ids:
        ids = sorted(dim_ids)
        ignored.append((_Cluster(ids=ids, seg_bbox=_bbox_of(segments, ids), faces=[]), "annotation"))
    views.extend(View(id=0, bbox=c.bbox, segment_ids=sorted(c.all_ids()), role=role) for c, role in ignored)
    for i, v in enumerate(views):
        v.id = i
    return views, warnings


def _bounds(bb: BBox) -> tuple[float, float, float, float]:
    return bb.min_x, bb.min_y, bb.max_x, bb.max_y


def _center(bb: BBox) -> tuple[float, float]:
    return (bb.min_x + bb.max_x) / 2, (bb.min_y + bb.max_y) / 2
