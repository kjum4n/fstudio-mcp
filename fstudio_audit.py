"""Static HMI audit and single-device PLC word-map comparison."""
from collections import Counter, defaultdict
import csv
import io
import json
import re
from zipfile import ZipFile

import fstudio_links as links


def plc_rows(m, path):
    f = m.allowed(path)
    if not f.is_file() or f.stat().st_size > m.MAX_FILE:
        raise ValueError('Expected a local PLC file up to 16 MiB')
    if f.suffix.lower() == '.owle':
        with ZipFile(f) as z:
            if z.namelist().count('Project') != 1 or z.getinfo('Project').file_size > 64 << 20:
                raise ValueError('Expected one OWLE Project up to 64 MiB')
            doc = json.loads(z.read('Project'))
        projects = [d for d in doc.values() if d.get('ProjectSettingModels')]
        if len(projects) != 1:
            raise ValueError('Ambiguous OWLE project')
        settings = projects[0]['ProjectSettingModels']
        # PR103 local register table only. Discriminator 5 contains remote commands.
        tables = [s['VariableModels'] for s in settings if s.get('Discriminator') == 1
                  and s.get('VariableModels')]
        if len(tables) != 1:
            raise ValueError('Expected one PR103 local register table')
        for v in tables[0]:
            width = {3: 1, 4: 2}.get(v.get('DataType'))
            if not width or type(v['Register']) is not int:
                raise ValueError('Unsupported OWLE data type or register. Supply CSV instead.')
            yield v['Name'], v['Register'], width, ''
    elif f.suffix.lower() == '.csv':
        data = f.read_text(encoding='utf-8-sig')
        reader = csv.DictReader(io.StringIO(data), delimiter=';' if ';' in data.partition('\n')[0] else ',')
        if not {'name', 'address', 'words'} <= set(reader.fieldnames or []):
            raise ValueError('CSV requires name,address,words and optional access')
        for row in reader:
            yield row['name'], int(row['address']), int(row['words']), (row.get('access') or '').strip().upper()
    else:
        raise ValueError('Expected .owle or .csv')


def table(m, path):
    by_word = defaultdict(list)
    rows = []
    size = 0
    for name, addr, width, access in plc_rows(m, path):
        size += width
        if (not isinstance(name, str) or not name.strip() or len(name) > 256 or
                not 0 <= addr < addr + width <= 65536 or size > 131072 or access not in ('', 'R', 'W', 'RW')):
            raise ValueError('Invalid PLC entry or excessive register map')
        row = dict(name=name, address=addr, words=width, access=access)
        rows.append(row)
        for word in range(addr, addr + width):
            by_word[word].append(row)
    if not rows:
        raise ValueError('Empty PLC table')
    return rows, by_word


# Recognize only the exact (words,addr,n) -> (words,@alias@,(addr),(n)*2) convention.
WRAPPER = re.compile(r'(?m)^[ \t]*#define[ \t]+(\w+)\(words,addr,n\)[ \t]+'
                     r'(GetMem|SetMem)\(words,@(\w+)@,\(addr\),\(n\)\*2\)[ \t]*$')
MEM = re.compile(r'\b(GetMem|SetMem)\s*\([^,;()]+,\s*@(\w+)@\s*,\s*([^,;]+),\s*([^;)]*)\)')
DEC = re.compile(r'0|[1-9][0-9]{0,5}')


def extra_calls(m, root):
    aliases = links.macro_aliases(m, root)
    code = links.IGNORED.sub(lambda x: re.sub(r'[^\n]', ' ', x[0]), m.text(root, 'SourceCode'))
    wrappers = list(WRAPPER.finditer(code))
    code = WRAPPER.sub(lambda x: ' ' * len(x[0]), code)
    for definition in wrappers:
        name, func, alias = definition.groups()
        pattern = r'\b' + re.escape(name) + r'\s*\([^,;()]+,\s*([^,;]+),\s*([^;)]*)\)'
        for hit in re.finditer(pattern, code):
            yield memory_call(aliases, code, hit, func, alias, *hit.groups(), 1)
    for hit in MEM.finditer(code):
        yield memory_call(aliases, code, hit, *hit.groups(), 2)
    for hit in re.finditer(r'\b((?:Get|Set)(?:DWord|Word|Bit|Float))\s*\(\s*@(\w+)@\s*,', code):
        if not links.CALL.match(code, hit.start()):
            yield memory_call(aliases, code, hit, *hit.groups(), '', '', 1)


def memory_call(aliases, code, hit, func, alias, addr, count, divisor):
    targets = aliases.get(alias, [])
    base = targets[0] if len(targets) == 1 else {}
    literal = DEC.fullmatch(addr.strip()) and DEC.fullmatch(count.strip())
    return dict(device=base.get('device', ''), register=base.get('register', ''),
                address=addr.strip() if literal else '', function=func, alias=alias,
                line=code.count('\n', 0, hit.start()) + 1,
                words=(int(count) + divisor - 1) // divisor if literal else 0)


def references(m, p, issue):
    known = {'screen': {s['id'] for s in m.screens(p)},
             'macro': {s['id'] for s in m.macros(p)}}
    for src, rel, b in links.edges(m, p):
        if rel in known and b['id'] not in known[rel] and b.get('function') not in ('Close', 'ControlBar'):
            issue('structure', 'unresolved_' + rel, source=src, target=b)
        if rel != 'address' or (src['kind'] == 'macro' and b['evidence'] == 'xml'):
            continue
        yield src, b
    for src, root in links.sources(m, p, 'macros', None):
        for b in extra_calls(m, root):
            yield src, b


def audit(m, p, args):
    path = args.get('plc_path')
    pair = (args.get('device_id', '').strip(), args.get('register_id', '').strip())
    if any(k in args and not args[k].strip() for k in ('device_id', 'register_id')):
        raise ValueError('Empty device or register')
    if bool(pair[0]) != bool(pair[1]) or (path and not all(pair)):
        raise ValueError('Specify device_id and register_id together for PLC comparison')
    if 'plc_path' in args and not path:
        raise ValueError('Empty plc_path')
    xml_delta, macro_delta = args.get('xml_delta', 0), args.get('macro_delta', 0)
    if not all(pair) and (xml_delta or macro_delta):
        raise ValueError('Address corrections require a selected device and register')
    rows, index = table(m, path) if path else ([], {})
    findings = []
    counts = Counter()
    start, limit = args.get('offset', 0), args.get('limit', 50)
    select = args.get('category', 'all')
    if select not in ('all', 'structure', 'conflict', 'coverage', 'unused', 'mismatch'):
        raise ValueError('Unknown category')
    total = 0

    def issue(group, code, **details):
        nonlocal total
        counts[code] += 1
        if select in ('all', group):
            if start <= total < start + limit:
                findings.append(dict(category=group, code=code, **details))
            total += 1

    check = m.call('fstudio_validate', dict(project_path=str(p)))
    for err in check['errors']:
        issue('structure', 'validation_error', detail=err)
    if not check['ok'] and any('file' in err for err in check['errors']):
        return dict(complete=False, counts=dict(counts), findings=findings, total=total,
                    offset=start, reason='Invalid XML, register comparison skipped')
    for word, items in sorted(index.items()):
        if len(items) > 1:
            issue('conflict', 'plc_overlap', address=word, variables=items[:8])
    writers = defaultdict(dict)
    uses = defaultdict(dict)
    seen = set()
    skipped = 0
    expanded = 0
    for src, b in references(m, p, issue):
        space = b['device'], b['register']
        if all(pair) and any(a and a != b for a, b in zip(space, pair)):
            continue
        func = b.get('function')
        prop = b.get('property_path', '')
        mode = ('W' if func.startswith('Set') else 'R') if func else (
            'W' if '/WriteAddress[' in prop else 'R' if '/ReadAddress[' in prop else '?')
        evidence = dict(src, mode=mode, device_id=space[0], register_id=space[1])
        if func:
            evidence.update(line=b['line'], function=func, alias=b['alias'])
        else:
            evidence.update(path=prop)
        width = b.get('words', 2 if func and func.endswith(('DWord', 'Float')) else 1)
        if b.get('word_count'):
            width = int(b['word_count']) if DEC.fullmatch(b['word_count']) else 0
        if not all(space) or not DEC.fullmatch(b['address']) or not 1 <= width <= 4096:
            issue('coverage', 'unresolved_reference', source=evidence)
            skipped += 1
            continue
        addr = int(b['address']) + (macro_delta if func else xml_delta)
        if addr < 0 or (path and addr + width > 65536):
            issue('mismatch', 'outside_range', address=addr, source=evidence)
            continue
        evidence.update(start=addr, words=width)
        expanded += width
        if expanded > 500000:
            raise ValueError('Too many word references. Narrow device/register selection.')
        owner = (src['file'], src.get('control_id') or ('' if func else prop))
        for word in range(addr, addr + width):
            seen.add((*space, word))
            if mode == 'W':
                writers[(*space, word, b.get('sub_address', ''))].setdefault(owner, evidence)
            if path:
                uses[word].setdefault((owner, mode), evidence)
    for (dev, reg, word, sub), owners in sorted(writers.items()):
        if len(owners) > 1:
            issue('conflict', 'multiple_writers', device_id=dev, register_id=reg, address=word,
                  sub_address=sub, owner_count=len(owners), sources=list(owners.values())[:8])
    if path:
        for word, owners in sorted(uses.items()):
            if word not in index:
                issue('mismatch', 'not_in_plc_table', address=word, sources=list(owners.values())[:4],
                      preceding_variables=index.get(word - 1, [])[:2])
            elif len(index[word]) == 1:
                entry = index[word][0]
                invalid = [e for e in owners.values() if entry['access'] and e['mode'] != '?'
                           and e['mode'] not in entry['access']]
                if invalid:
                    issue('mismatch', 'access_mismatch', variable=entry, address=word, sources=invalid[:4])
        for row in rows:
            used = sum(n in uses for n in range(row['address'], row['address'] + row['words']))
            if not used:
                issue('unused', 'no_static_hmi_reference', variable=row)
            elif used < row['words']:
                issue('coverage', 'partial_word_coverage', variable=row, referenced_words=used)
    return dict(complete=True, counts=dict(counts), total=total, offset=start, findings=findings,
                distinct_words=len(seen), unresolved=skipped, plc_compared=bool(path),
                plc_variables=len(rows), plc_words=len(index), matched_words=len(index.keys() & uses.keys()),
                device_id=pair[0], register_id=pair[1], xml_delta=xml_delta, macro_delta=macro_delta,
                scope='Static candidates only. Unknown access, dynamic expressions, missing XML addresses, '
                      'other PLC clients and system registers can affect results. No runtime or PLC logic verification.')
