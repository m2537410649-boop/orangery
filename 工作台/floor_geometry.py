"""Identify space candidates and reconcile their boundaries before emitting features."""
import math

from shapely.geometry import Point, Polygon, box
from shapely.strtree import STRtree

import plan as room_plan

from features import AC_OUTDOOR, BALCONY, clip_floor_at_windows, find_windows, fit_to_curves
from window_geometry import curved_frames
from flue import attach_flues
from pipe_duct import attach_pipes
from structure import BAY, COLUMN, ac_niches, bay_outlines, framed_columns, outlines
from window_geometry import axis_line, covered


def equipment_outlines(entities):
    ac_shapes = []
    for ent in entities:
        if (ent.typ not in ('POLYLINE', 'LWPOLYLINE') or not AC_OUTDOOR.search(ent.layer)
                or ent.arcs or len(ent.pts) < 4 or math.dist(ent.pts[0], ent.pts[-1]) > .1):
            continue
        shape = Polygon(ent.pts)
        if not shape.is_valid or not 0.08 <= shape.area/1e6 <= 15:
            continue
        if any(shape.intersection(old).area >= .85*max(shape.area, old.area) for old,_ in ac_shapes):
            continue
        ac_shapes.append((shape, ent.layer))
    return ac_shapes


def room_candidates(rooms, entities, marks, ac_shapes):
    balcony_text = [(e.text.strip(), Point(e.mid or e.pts[0])) for e in entities
                    if e.text and e.pts and len(e.text.strip()) <= 12 and BALCONY.search(e.text)]
    ac_text = [(e.text.strip(), Point(e.mid or e.pts[0])) for e in entities
               if e.text and e.pts and len(e.text.strip()) <= 28 and AC_OUTDOOR.search(e.text)]
    items, bad_contours = [], 0
    for row in rooms:
        poly = row['poly']
        if len(poly) < 3 or row['area'] <= 0:
            continue
        shape = Polygon(poly)
        if not shape.is_valid:
            shape = shape.buffer(0)
            if shape.geom_type != 'Polygon' or shape.is_empty or shape.interiors:
                bad_contours += 1
                continue
            poly = list(shape.exterior.coords)[:-1]
        if shape.is_empty or shape.area < 1:
            bad_contours += 1
            continue
        anchor = shape.representative_point()
        in_shape = [m for m in marks if shape.covers(Point(m['at']))]
        name = row.get('name')
        balcony_names = {text for text, at in balcony_text if shape.covers(at)}
        legacy_name = name or (next(iter(balcony_names)) if len(balcony_names) == 1 else '')
        identity_kind = 'balcony' if BALCONY.search(legacy_name) else 'room'
        ac_names = {text for text, at in ac_text if shape.covers(at)
                    and not any(outline.covers(at) and outline.intersection(shape).area < .75*shape.area
                                for outline,_ in ac_shapes)}
        if not name and len(ac_names) == 1 and shape.area <= 15e6:
            name = next(iter(ac_names))
        if not name:
            name = legacy_name or None
        items.append({
            'name': name, 'identityKind': identity_kind,
            'anchor': [anchor.x, anchor.y], 'polygon': poly, 'area': row['area'],
            'perimeter': row['perim'], 'drawnArea': in_shape[0]['S'] if len(in_shape) == 1 else None,
        })

    return items, ac_text, bad_contours


def resolve_equipment(items, ac_shapes, ac_text, structural_entities, wall_layers):
    overlap_count = 0
    for shape, layer in ac_shapes:
        for item in items:
            old = Polygon(item['polygon'])
            if old.intersection(shape).area < .8*max(old.area, shape.area):
                continue
            item.update(kind='ac-outdoor', name=item['name'] if AC_OUTDOOR.search(item['name'] or '') else '空调外机位',
                        evidence=f'外机位图层的闭合轮廓：{layer}', polygon=list(shape.exterior.coords)[:-1],
                        drawnArea=None)
            at = shape.representative_point()
            item['anchor'] = [at.x, at.y]
            break
        else:
            for item in items:
                if item.get('kind') == 'ac-outdoor':
                    continue
                other = Polygon(item['polygon'])
                if other.intersection(shape).area <= 1:
                    continue
                trimmed = other.difference(shape)
                if trimmed.geom_type == 'Polygon' and not trimmed.is_empty and not trimmed.interiors:
                    pos = trimmed.representative_point()
                    item.update(polygon=list(trimmed.exterior.coords)[:-1], anchor=[pos.x,pos.y])
                else:
                    overlap_count += 1
            at = shape.representative_point()
            names = {text for text, pt in ac_text if shape.covers(pt)}
            items.append(dict(kind='ac-outdoor', name=next(iter(names)) if len(names)==1 else '空调外机位',
                              polygon=list(shape.exterior.coords)[:-1], anchor=[at.x,at.y], drawnArea=None,
                              evidence=f'外机位图层的闭合轮廓：{layer}'))

    for shape in ac_niches(structural_entities, wall_layers, items):
        at = shape.representative_point()
        items.append(dict(kind='ac-outdoor',name='空调外机位',polygon=list(shape.exterior.coords)[:-1],
                          anchor=[at.x,at.y],drawnArea=None,
                          evidence='A、C 字样与带对角线的设备符号；外侧三面有墙'))

    return overlap_count


def resolve_bays_and_columns(items, entities, walls):
    bay_labels = [(e.text.strip(), Point(e.mid or e.pts[0])) for e in entities
                  if e.text and e.pts and len(e.text.strip())<=20 and BAY.search(e.text)]
    for item in items:
        if item.get('kind'):
            continue
        shape = Polygon(item['polygon'])
        if not item['name'] and shape.area<=8e6 and any(shape.covers(pt) for _,pt in bay_labels):
            item.update(kind='bay-window',name='外飘窗台',evidence='独立轮廓内有外飘窗文字')
    detected = bay_outlines(entities, walls, items)
    detected += [(shape,kind,evidence,None) for shape,kind,evidence in outlines(entities, COLUMN, 'column', (12_000, 8_000_000))]
    named = [shape for shape,kind,_,_ in detected if kind=='column']
    detected += [(shape,'column','墙体交接处的闭合方框：至少两侧有墙止于其边，且比相接墙体宽',None)
                 for shape in framed_columns(entities, items) if not any(shape.intersects(n) for n in named)]
    bay_overlap = 0
    for shape, kind, evidence, depth in detected:
        name = '外飘窗台' if kind=='bay-window' else '柱子'
        existing = next((item for item in items if item.get('kind') in (None,kind)
                         and shape.intersection(Polygon(item['polygon'])).area >= .8*max(shape.area,Polygon(item['polygon']).area)),None)
        at = shape.representative_point()
        fields = dict(kind=kind,name=name,evidence=evidence,polygon=list(shape.exterior.coords)[:-1],
                      anchor=[at.x,at.y],drawnArea=None,bayDepth=depth)
        if existing:
            existing.update(fields)
        else:
            items.append(fields)
            if kind=='bay-window':
                for item in items:
                    if item.get('kind') or BALCONY.search(item.get('name') or ''):
                        continue
                    old=Polygon(item['polygon'])
                    if old.intersection(shape).area<1:
                        continue
                    clipped=old.difference(shape)
                    if clipped.geom_type=='Polygon' and not clipped.interiors and not clipped.is_empty:
                        at=clipped.representative_point()
                        item.update(polygon=list(clipped.exterior.coords)[:-1],anchor=[at.x,at.y])
                    else:
                        bay_overlap+=1
    return bay_overlap


def extend_to_back_wall(items, walls, windows):
    """Use the back of a recess when its two walls continue past an isolated stroke."""
    by_axis = [[],[]]
    spans = [set(),set()]
    for a,b in walls:
        direction = room_plan._axis((a,b))
        if not direction:
            continue
        axis = int(direction=='v')
        lo,hi = sorted((a[axis],b[axis]))
        spans[axis].add((a[1-axis],lo,hi))
        by_axis[axis].append(axis_line(axis,a[1-axis],lo,hi))
    index = [STRtree(family) for family in by_axis]
    floors = [Polygon(r['polygon']) for r in items]
    glass = [Polygon(w['points']) for w in windows if w.get('solid')]
    occupied = STRtree(floors+glass)
    thin,thick = room_plan.T0,room_plan.T1
    updates = []
    for item,floor in zip(items,floors):
        if not floor.is_valid or item.get('kind') or item.get('drawnArea') is not None:
            continue
        candidates = []
        points = list(floor.exterior.coords)
        for a,b in zip(points,points[1:]):
            direction = room_plan._axis((a,b))
            if not direction or math.dist(a,b)<room_plan.rules.PAIR_MIN_RUN:
                continue
            axis = int(direction=='v')
            off = 1-axis
            lo,hi = sorted((a[axis],b[axis]))
            seam = a[off]
            if (seam,lo,hi) not in spans[axis]:
                continue
            mid = (lo+hi)/2
            outside = 1 if floor.contains(Point((mid,seam-2) if axis==0 else (seam-2,mid))) else -1
            for back,start,stop in sorted(spans[axis]):
                depth = outside*(back-seam)
                if not thin<=depth<=thick or start>lo or stop<hi:
                    continue
                # At least one end of the back face continues across an
                # adjoining wall. The stroke at the room edge stops at both.
                if max(lo-start,stop-hi)<thin:
                    continue
                s,t = sorted((seam,back))
                extension = box(lo,s,hi,t) if axis==0 else box(s,lo,t,hi)
                inner = extension.buffer(-2)
                if len(occupied.query(inner,predicate='intersects')):
                    continue
                if any(len(family.query(inner,predicate='intersects')) for family in index):
                    continue
                begin,end = sorted((seam-outside*depth,back))
                sides = []
                for face,flank in ((lo,-1),(hi,1)):
                    if not covered(axis_line(off,face,begin,end),index[off]):
                        break
                    candidates_for_side = [c for c,_,_ in spans[off] if thin<=flank*(c-face)<=thick
                                           and covered(axis_line(off,c,begin,end),index[off])]
                    if not candidates_for_side:
                        break
                    sides.append(min(candidates_for_side,key=lambda c:abs(c-face)))
                if len(sides)!=2:
                    continue
                # The back line must have its own paired outer face.
                if not any(thin<=outside*(outer-back)<=thick and x<=sides[0] and y>=sides[1]
                           for outer,x,y in spans[axis]):
                    continue
                candidates.append(extension)
        if len(candidates)!=1:
            continue
        merged = floor.union(candidates[0]).simplify(0)
        if merged.geom_type!='Polygon' or merged.interiors or not merged.is_valid:
            continue
        updates.append((item,merged,candidates[0]))
    additions = STRtree([extension for _,_,extension in updates])
    for item,merged,extension in updates:
        others = [additions.geometries[j] for j in additions.query(extension,predicate='intersects')]
        if sum(extension.intersection(other).area>1 for other in others)!=1:
            continue
        anchor = merged.representative_point()
        note = '两侧墙面连续，沿成对后墙量算凹位'
        evidence = f"{item['evidence']}；{note}" if item.get('evidence') else note
        item.update(polygon=list(merged.exterior.coords)[:-1], anchor=[anchor.x,anchor.y],
                    area=merged.area/1e6, perimeter=merged.length/1000,evidence=evidence)


def finish_boundaries(items, plan, entities, structural_entities, view, pipes, glazing=()):
    # A flue belongs to its adjoining room. Glazing is excluded from floor
    # area, then any duct is assigned against the final room outline.
    curves = curved_frames([*entities, *glazing])
    windows = list(find_windows(plan, entities, glazing, curves))
    fit_to_curves(items, curves)
    extend_to_back_wall(items,plan['walls'],windows)
    attach_flues(structural_entities, plan['walls'], set(plan['wall_layers']), items, box(*view))
    window_conflicts = clip_floor_at_windows(items, windows)
    attach_pipes(pipes, items)
    return windows, window_conflicts
