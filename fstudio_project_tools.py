"""Offline context and narrowly scoped control edits; no vendor cloud or GUI."""
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

GEOMETRY = ('X', 'Y', 'Width', 'Height')


def selected(m, project_path, relative, control_id, write=False):
    p = m.project(project_path)
    if write:
        m.allowed(p, True)
    rel = Path(relative)
    if rel.is_absolute() or '..' in rel.parts:
        raise ValueError('Expected project-relative screen path')
    f = m.allowed(p / rel, write)
    if not f.is_relative_to(p / 'HMI/Frame') or f.suffix != '.wcfg':
        raise ValueError('Expected screen wcfg inside project HMI/Frame')
    digest = m.SHA(f)
    root = m.xml(f)
    if m.SHA(f) != digest:
        raise ValueError('Screen changed while reading')
    gs = root.find(m.Q('Graphicses'))
    matches = [g for g in ([] if gs is None else gs) if m.text(g, 'UniqueId') == control_id]
    if len(matches) != 1:
        raise ValueError('Expected exactly one top-level control with this ID')
    return p, f, root, matches[0], digest


def leaves(node, prefix=''):
    """Indexed XML paths identify translated/state-specific fields exactly."""
    rows = []
    counts = {}
    for child in node:
        name = child.tag.split('}')[-1]
        counts[name] = counts.get(name, 0) + 1
        path = prefix + '/' + name + '[' + str(counts[name]) + ']'
        if len(child):
            rows.extend(leaves(child, path))
        else:
            rows.append({'path': path, 'value': child.text or ''})
    return rows


def positions(m, control):
    return [e for e in control.iter(m.Q('Position'))
            if all(e.find(m.Q(k)) is not None for k in GEOMETRY)]


def inspect(m, a):
    p, f, root, control, digest = selected(m, a['project_path'], a['file'], a['control_id'])
    props = leaves(control)
    query = a.get('query', '').casefold()
    props = [x for x in props if query in (x['path'] + ' ' + x['value']).casefold()]
    offset, limit = a.get('offset', 0), a.get('limit', 100)
    return {'file': str(f.relative_to(p)), 'sha256': digest, 'control_id': a['control_id'],
            'type': control.get('{http://www.w3.org/2001/XMLSchema-instance}type', ''),
            'screen': m.text(root, 'Name'), 'total': len(props), 'offset': offset,
            'properties': props[offset:offset + limit],
            'geometry_candidates': [{k: m.text(e, k) for k in GEOMETRY} for e in positions(m, control)],
            'scope': 'Current source XML; not the running editor or device state.'}


def search(m, p, a):
    query = a['query'].strip()
    kind = a.get('kind', 'all')
    if not query or len(query) > 500 or kind not in ('all', 'controls', 'macros'):
        raise ValueError('Expected non-empty literal query up to 500 characters and valid kind')
    rows = []
    needle = query.casefold()
    if kind in ('all', 'controls'):
        for row in m.controls(p):
            if needle in json.dumps(row, ensure_ascii=False).casefold():
                rows.append({'kind': 'control', **row, 'sha256': m.SHA(p / row['file'])})
    if kind in ('all', 'macros'):
        for row in m.macros(p, True):
            if needle not in json.dumps(row, ensure_ascii=False).casefold():
                continue
            code = row.pop('source')
            matches = [{'line': i, 'text': line[:500]} for i, line in enumerate(code.splitlines(), 1)
                       if needle in line.casefold()]
            rows.append({'kind': 'macro', **row, 'matching_lines': matches[:20],
                         'matching_line_count': len(matches)})
    offset, limit = a.get('offset', 0), a.get('limit', 50)
    return {'total': len(rows), 'offset': offset, 'results': rows[offset:offset + limit],
            'scope': 'Literal search of source controls/addresses and macro code; no cloud, editor index or inferred address mapping.'}


def number(value):
    try:
        n = Decimal(value)
    except (InvalidOperation, TypeError):
        raise ValueError('Unsupported geometry value') from None
    if not n.is_finite():
        raise ValueError('Non-finite geometry value')
    return n


def update(m, a):
    p, f, root, control, digest = selected(m, a['project_path'], a['file'], a['control_id'], True)
    if digest != a['expected_sha256']:
        raise ValueError('File changed: expected SHA256 does not match')
    changes = []
    requested = {k: a[k.lower()] for k in GEOMETRY if k.lower() in a}
    if requested:
        candidates = positions(m, control)
        if len(candidates) != 1:
            raise ValueError('Geometry must have exactly one complete Position; grouped/ambiguous controls unsupported')
        pos = candidates[0]
        values = {k: number(m.text(pos, k)) for k in GEOMETRY}
        for k, v in requested.items():
            if type(v) is not int or v < (1 if k in ('Width', 'Height') else 0) or v > 32768:
                raise ValueError('Geometry requires bounded integer pixel values')
            values[k] = Decimal(v)
        width, height = number(m.text(root, 'Width')), number(m.text(root, 'Height'))
        if values['X'] < 0 or values['Y'] < 0 or values['Width'] <= 0 or values['Height'] <= 0:
            raise ValueError('Invalid control rectangle')
        if values['X'] + values['Width'] > width or values['Y'] + values['Height'] > height:
            raise ValueError('Control rectangle would exceed screen bounds')
        for k in ('Width', 'Height'):
            for prefix, op in [('Min', lambda x, y: x < y), ('Max', lambda x, y: x > y)]:
                raw = m.text(pos, prefix + k)
                if raw and raw.upper() != 'INF' and op(values[k], number(raw)):
                    raise ValueError('Control rectangle violates vendor size limits')
        for k, v in requested.items():
            e = pos.find(m.Q(k))
            if number(e.text) != Decimal(v):
                changes.append({'field': k, 'old': e.text, 'new': str(v)})
                e.text = str(v)
    label_keys = ('old_label', 'new_label', 'expected_matches')
    if any(k in a for k in label_keys):
        if not all(k in a for k in label_keys) or not a['old_label'] or len(a['new_label']) > 4096:
            raise ValueError('Label edit requires old_label, new_label and expected_matches')
        found = [e for e in control.iter() if e.tag in (m.Q('LabelContent'), m.Q('Text')) and e.text == a['old_label']]
        if type(a['expected_matches']) is not int or len(found) != a['expected_matches'] or not found:
            raise ValueError('Label match count differs from reviewed count in selected control')
        if a['old_label'] != a['new_label']:
            for e in found:
                e.text = a['new_label']
            changes.append({'field': 'label', 'old': a['old_label'], 'new': a['new_label'], 'matches': len(found)})
    if not changes:
        raise ValueError('No effective supported changes requested')
    # Reject text that cannot be represented in valid XML before touching disk.
    m.ET.fromstring(m.ET.tostring(root, encoding='utf-8'))
    dry = a.get('dry_run', True)
    if m.SHA(f) != digest:
        raise ValueError('File changed during edit')
    if not dry:
        m.atomic_xml(f, root)
    return {'dry_run': dry, 'file': str(f), 'control_id': a['control_id'], 'changes': changes,
            'before_sha256': digest, 'after_sha256': m.SHA(f),
            'native_editor_save_and_build': 'required; SQLite cache and binaries are not rewritten'}
