#!/usr/bin/env python3
"""Inspect Nix GC eligibility and live roots without running garbage collection.

NAR sizes describe serialized store objects, not physical disk allocation.
The commands are separate observations, not an atomic snapshot of the store.
In JSON, profile_generations and other_roots refer to root_targets by store path.
Unique bytes are not a removal estimate: aliases and GC policies can pin paths.
GC eligible NAR bytes cover only paths with Nix size metadata; print-dead can
also list unregistered paths such as leftover lock files.

Simulation only queries the store. Nix's root query may tidy stale internal
root records; it does not remove any selected root or collect store paths.
"""

import argparse
from collections import defaultdict, deque
import hashlib
import json
import os
import re
import subprocess
import sys


# Leave room for the environment and fixed command arguments.
BATCH_BYTES = 64 * 1024
BATCH_PATHS = 1024
TIMEOUT = 180
CHOOSER_LINES = 5000
CHOOSER_BYTES = 850_000
OVERLAY_PATHS = 4096
STORE_PATH = re.compile(r'/+(?:[^/\r\n]+/)*[0-9a-z]{32}-[a-zA-Z0-9+._?=-]+\Z')
GENERATION = re.compile(r'(.+)-([0-9]+)-link\Z')
ROOT_ID = re.compile(r'[0-9a-f]{64}\Z')


class ReportError(Exception):
    pass


def run_nix(command):
    try:
        return subprocess.run(command, capture_output=True, encoding='utf-8',
                              errors='surrogateescape', timeout=TIMEOUT,
                              env={**os.environ, 'LC_ALL': 'C'})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ReportError(str(error)) from error


def checked(result, operation):
    if result.returncode:
        detail = result.stderr.strip() or f'exit {result.returncode}'
        raise ReportError(f'{operation}: {detail}')
    return result.stdout


def parse_paths(output):
    paths = set()
    for path in output.splitlines():
        if not STORE_PATH.fullmatch(path):
            raise ReportError(f'Unrecognized Nix store path: {path!r}')
        paths.add(path)
    return paths


def parse_roots(output):
    roots = defaultdict(set)
    for line in output.rstrip('\n').split('\n') if output else ():
        root, separator, target = line.rpartition(' -> ')
        if not separator or not root or not STORE_PATH.fullmatch(target):
            raise ReportError(f'Unrecognized Nix GC root: {line!r}')
        # Newer Nix quotes filesystem root names. Older Nix prints them raw.
        if root.startswith('"') and root.endswith('"'):
            root = re.sub(r'\\(["\\])', r'\1', root[1:-1])
        roots[target].add(root)
    return roots


def batches(paths):
    batch, size = [], 0
    for path in sorted(paths):
        # Include the argument pointer as well as the string terminator.
        length = len(os.fsencode(path)) + 9
        if batch and (size + length > BATCH_BYTES or len(batch) >= BATCH_PATHS):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += length
    if batch:
        yield batch


def parse_path_info(output):
    try:
        data = json.loads(output)
        if isinstance(data, list):  # Older Nix uses a list of objects.
            data = {entry['path']: entry for entry in data}
        if not isinstance(data, dict):
            raise ValueError('expected a JSON object or array')
        info = {}
        for path, row in data.items():
            if row is None or (isinstance(row, dict) and row.get('valid') is False):
                continue
            size, refs = row['narSize'], row['references']
            if (not STORE_PATH.fullmatch(path) or type(size) is not int or size < 0
                    or not isinstance(refs, list)
                    or not all(STORE_PATH.fullmatch(ref) for ref in refs)):
                raise ValueError(f'invalid metadata for {path!r}')
            info[path] = size, refs
        return info
    except (ValueError, TypeError, KeyError) as error:
        raise ReportError(f'Invalid nix path-info JSON: {error}') from error


class NixQueries:
    def __init__(self, run=run_nix):
        self.run = run
        self.json_format = ['--json-format', '1']

    def gc(self, flag):
        return checked(self.run(['nix-store', '--gc', flag]), flag)

    def path_info(self, paths, recursive=False):
        info = {}
        command = ['nix', '--offline', '--extra-experimental-features', 'nix-command',
                   'path-info', '--json']
        if recursive:
            command.append('--recursive')
        for batch in batches(paths):
            # Earlier recursive batches may already cover these target paths.
            pending = [path for path in batch if path not in info]
            if not pending:
                continue
            result = self.run(command + self.json_format + pending)
            if (result.returncode and self.json_format and '--json-format' in result.stderr
                    and re.search(r'unrecogni[sz]ed|unknown', result.stderr, re.IGNORECASE)):
                self.json_format = []
                result = self.run(command + pending)
            info.update(parse_path_info(checked(result, 'nix path-info')))
        return info


def link_destination(path):
    return os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path)))


def profile_status(profile, generation_links):
    # Read the selection link, not the final store target: two generations can
    # refer to the same output. Do not use nix-env --list-generations, which
    # tries to open/create a profile lock even for this read-only operation.
    path = profile
    seen = set()
    try:
        while path not in seen:
            seen.add(path)
            path = link_destination(path)
            if path in generation_links:
                return path
            if STORE_PATH.fullmatch(path):
                break
    except OSError:
        pass
    return None


def profile_directories():
    state_dir = os.environ.get('NIX_STATE_DIR', '/nix/var/nix')
    system_profiles = os.path.join(state_dir, 'profiles') + '/'
    xdg_state = os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')
    user_profiles = os.path.join(xdg_state, 'nix', 'profiles') + '/'
    return system_profiles, user_profiles


def find_profiles(roots):
    profile_dirs = profile_directories()
    candidates = defaultdict(list)
    for target, aliases in roots.items():
        for alias in aliases:
            match = GENERATION.fullmatch(alias)
            if alias.startswith('/') and match:
                profile, generation = match.groups()
                candidates[profile].append((alias, int(generation), target))
    generations = []
    for profile, rows in sorted(candidates.items()):
        active = profile_status(profile, {row[0] for row in rows})
        # Standard directories cover system and per-user profiles. Also
        # recognize custom profiles when their selection link identifies them.
        if not (active or profile.startswith(profile_dirs)
                or os.path.dirname(profile).endswith('/nix/profiles')):
            continue
        for alias, generation, target in sorted(rows, key=lambda row: (-row[1], row[0], row[2])):
            status = ('active' if alias == active else 'old') if active else 'unknown'
            generations.append(dict(profile=profile, generation=generation, root=alias,
                                    target=target, status=status))
    return generations


def alias_order(alias):
    return (not alias.startswith('/') or alias.startswith('/proc/'), alias)


def live_sizes(roots, info):
    # Remember the first owner of each path. When a second distinct target
    # reaches it, take its size back from the first owner's unique total.
    # This uses O(paths + targets) memory even for highly overlapping closures.
    owner, unique, totals = {}, dict.fromkeys(roots, 0), {}
    missing = set()
    for target in roots:
        seen, pending, total = set(), [target], 0
        complete = True
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            if path not in info:
                missing.add(path)
                complete = False
                continue
            size, refs = info[path]
            pending.extend(refs)
            total += size
            if path not in owner:
                owner[path] = target
                unique[target] += size
            elif owner[path] is not None:
                unique[owner[path]] -= size
                owner[path] = None
        totals[target] = total if complete else None
    data = {}
    for target, aliases in sorted(roots.items()):
        total = totals[target]
        data[target] = dict(aliases=sorted(aliases, key=alias_order), closure_nar_bytes=total,
                            unique_nar_bytes=None if missing else unique[target],
                            shared_nar_bytes=None if missing else total - unique[target])
    return data, missing


def collect(queries):
    roots = parse_roots(queries.gc('--print-roots'))
    dead = parse_paths(queries.gc('--print-dead'))
    profiles = find_profiles(roots)
    live_info = queries.path_info(roots, recursive=True)
    dead_info = queries.path_info(dead - live_info.keys())
    missing_dead = dead - live_info.keys() - dead_info.keys()
    paths = [dict(path=path, nar_bytes=(live_info.get(path) or dead_info.get(path, (None,)))[0])
             for path in sorted(dead)]
    gc = dict(eligible_nar_bytes=sum(row['nar_bytes'] for row in paths
                                    if row['nar_bytes'] is not None),
              eligible_path_count=len(dead), sized_path_count=len(dead) - len(missing_dead),
              paths=paths)
    targets, missing_live = live_sizes(roots, live_info)
    profile_targets = {row['target'] for row in profiles}
    other = sorted(roots.keys() - profile_targets,
                   key=lambda path: (targets[path]['closure_nar_bytes'] is None,
                                     -(targets[path]['closure_nar_bytes'] or 0), path))
    warnings = []
    if missing_dead:
        warnings.append(f'{len(missing_dead):,} listed dead paths have no NAR size; excluded from bytes.')
    if missing_live:
        warnings.append(f'{len(missing_live)} live closure paths have missing metadata.')
    if dead & live_info.keys():
        warnings.append('Some paths appeared both live and dead; the store changed during inspection.')
    return dict(gc=gc, profile_generations=profiles, root_targets=targets, other_roots=other,
                root_count=sum(len(aliases) for aliases in roots.values()),
                missing_live_paths=sorted(missing_live), warnings=warnings)


def size_label(size):
    if size is None:
        return '?'
    if size < 1024:
        return f'{size} B'
    value = size
    for unit in ('KiB', 'MiB', 'GiB', 'TiB', 'PiB', 'EiB'):
        value /= 1024
        if value < 1024 or unit == 'EiB':
            return f'{value:.1f} {unit}'


def one_line(text):
    return ''.join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def compact_line(line):
    if len(line) <= 85:
        return line
    # Root basenames and generation numbers are usually at the end.
    return line[:55] + '...' + line[-27:]


def brief_lines(lines):
    if len(lines) > 80:
        lines = lines[:79] + ['More details are available with --all.']
    return [compact_line(one_line(line)) for line in lines]


def human(report, show_all=False):
    gc = report['gc']
    profiles, others, targets = (report[key] for key in
                                 ('profile_generations', 'other_roots', 'root_targets'))
    eligible = size_label(gc['eligible_nar_bytes'])
    lines = [f'GC eligible: {eligible} NAR ({gc["sized_path_count"]:,} of '
             f'{gc["eligible_path_count"]:,} dead paths sized)',
             f'{report["root_count"]:,} GC root entries point to {len(targets):,} distinct targets.',
             'Sizes are NAR bytes, not disk space. Closure totals are not additive.',
             'Unique means no other target shares those bytes; aliases can still pin them.']
    lines += [f'Warning: {warning}' for warning in report['warnings']]
    shown = set()

    def add_target(path, label):
        data = targets[path]
        if path in shown:
            suffix = f' -> {path}' if show_all else ''
            lines.append(f'  same target: {label}{suffix}')
            return
        shown.add(path)
        total, shared, unique = (size_label(data[f'{key}_nar_bytes'])
                                 for key in ('closure', 'shared', 'unique'))
        aliases = data['aliases']
        count = f' [{len(aliases):,} roots]' if len(aliases) > 1 else ''
        lines.append(f'  {total:>10} {shared:>10} {unique:>10}  {label}{count}')
        if show_all:
            lines.append(f'    target: {path}')
            lines.extend(f'    root: {alias}' for alias in aliases)

    lines.extend(['', f'Profile generations ({len(profiles):,}) — active = selected by profile link',
                  '       Total     Shared     Unique  Generation'])
    if not show_all:
        profiles = sorted(profiles, key=lambda row: row['status'] != 'active')
    limit = len(profiles) if show_all else 30
    for row in profiles[:limit]:
        add_target(row['target'], f'{row["status"]:7} {row["root"]}')
    if len(profiles) > limit:
        lines.append(f'  {len(profiles) - limit:,} more generations; use --all or --json.')
    lines.extend(['', f'Other root targets ({len(others):,}), largest closures first',
                  '       Total     Shared     Unique  Root'])
    limit = len(others) if show_all else max(0, 79 - len(lines))
    for path in others[:limit]:
        add_target(path, targets[path]['aliases'][0])
    if len(others) > limit:
        lines.append(f'  {len(others) - limit:,} more targets; use --all or --json.')
    if show_all:
        lines.extend(['', f'GC-eligible paths ({gc["eligible_path_count"]:,})'])
        lines.extend(f'  {size_label(row["nar_bytes"]):>10}  {row["path"]}' for row in gc['paths'])
    lines = [one_line(line) for line in lines] if show_all else brief_lines(lines)
    return '\n'.join(lines)


def root_id(alias, target):
    # Use the filesystem bytes, including surrogateescaped names. NUL cannot
    # occur in a path, so it separates the two fields without ambiguity.
    return hashlib.sha256(os.fsencode(alias) + b'\0' + os.fsencode(target)).hexdigest()


def scenario_roots(queries):
    roots = parse_roots(queries.gc('--print-roots'))
    profiles = {(row['root'], row['target']): row for row in find_profiles(roots)}
    alias_counts = defaultdict(int)
    for aliases in roots.values():
        for alias in aliases:
            alias_counts[alias] += 1
    rows = {}
    state_dir = os.environ.get('NIX_STATE_DIR', '/nix/var/nix')
    transient_dirs = ('/proc', '/sys', '/dev', '/run', '/var/run', os.path.join(state_dir, 'temproots'))
    active_links = {base + '/' + name for base in ('/run', '/var/run', os.path.join(state_dir, 'gcroots'))
                    for name in ('booted-system', 'current-system')}
    active_links.update(row['profile'] for row in profiles.values() if row['status'] == 'active')
    active_links.add(os.path.expanduser('~/.nix-profile'))
    profile_dirs = profile_directories()
    for target, aliases in roots.items():
        for alias in aliases:
            profile = profiles.get((alias, target))
            path = os.path.normpath(alias)
            generation = GENERATION.fullmatch(path)
            if (path in active_links or (profile and profile['status'] == 'active')
                    or (path.startswith(profile_dirs) and not generation)):
                status = 'active'
            elif not alias.startswith('/') or any(path == base or path.startswith(base + '/')
                                                  for base in transient_dirs):
                status = 'transient'
            elif alias_counts[alias] != 1:
                status = 'unknown'
            elif profile:
                status = profile['status']
            elif generation:
                # A custom profile may have an unreadable selector or its
                # active generation may be absent from this root listing.
                status = 'unknown'
            else:
                status = 'persistent'
            identifier = root_id(alias, target)
            rows[identifier] = dict(id=identifier, root=alias, target=target, status=status)
            if profile:
                rows[identifier].update(profile=profile['profile'], generation=profile['generation'])
    return rows


def selectable(row):
    return row['status'] in ('old', 'persistent')


def stable_roots(rows):
    return {key: row for key, row in rows.items() if row['status'] != 'transient'}


def chooser(queries):
    before = scenario_roots(queries)
    info = queries.path_info({row['target'] for row in before.values() if selectable(row)}, recursive=True)
    after = scenario_roots(queries)
    if stable_roots(before) != stable_roots(after):
        return 'GC roots or profile selections changed. Refresh to choose roots.'
    rows = sorted((row for row in after.values() if selectable(row)),
                  key=lambda row: (row['status'] != 'old', row.get('profile', ''),
                                   -row.get('generation', 0), row['root']))
    totals = {}
    lines, used = [], 0
    truncated = 'More roots are available; use the CLI to select an absolute root alias.'
    # Leave room for the advice and count final newlines (including print's).
    for row in rows:
        target = row['target']
        if target not in totals:
            paths, _ = reachable([row], info)
            totals[target] = (sum(info[path][0] for path in paths)
                              if paths.keys() <= info.keys() else None)
        total = totals[target]
        if total is None:
            continue
        kind = 'old' if row['status'] == 'old' else 'root'
        label = one_line(f'{kind} | {size_label(total)} NAR closure | {row["root"]}')
        line = f'@{row["id"]} {label}'
        size = len(line.encode('utf-8')) + 1
        if len(lines) >= CHOOSER_LINES - 1 or used + size + len(truncated) + 1 > CHOOSER_BYTES:
            lines.append(truncated)
            break
        lines.append(line)
        used += size
    return '\n'.join(lines) or 'No old generations or persistent roots with known sizes to choose.'


def resolve_selection(rows, ids, aliases):
    selected, rejected = set(), []
    by_alias = defaultdict(list)
    for row in rows.values():
        by_alias[row['root']].append(row)

    def resolve(row, description):
        if row is None:
            rejected.append(f'{description} not found; refresh the root list.')
        elif not selectable(row):
            rejected.append(f'{row["root"]} is {row["status"]} and cannot be excluded.')
        else:
            selected.add(row['id'])

    for identifier in dict.fromkeys(ids):
        resolve(rows.get(identifier), f'Root ID {identifier}')
    for alias in dict.fromkeys(aliases):
        matches = by_alias[alias]
        if len(matches) > 1:
            rejected.append(f'{alias} maps to multiple targets and cannot be excluded.')
        else:
            resolve(matches[0] if matches else None, f'Root alias {alias}')
    return selected, rejected


def reachable(rows, info):
    # Multi-source BFS gives the closure union and one shortest witness per
    # path. Record predecessors, not whole chains, so sharing and cycles cost
    # no more memory than the number of distinct reachable objects.
    parent, starts, pending = {}, {}, deque()
    for row in rows:
        target = row['target']
        if target not in parent:
            parent[target] = None
            starts[target] = row
            pending.append(target)
    while pending:
        path = pending.popleft()
        for ref in info.get(path, (0, ()))[1]:
            if ref not in parent:
                parent[ref] = path
                pending.append(ref)
    return parent, starts


def package_name(path):
    return os.path.basename(path).partition('-')[2]


def matches_why(path, term):
    if term.startswith('/'):
        return path == term
    return term.casefold() in package_name(path).casefold()


def simulate(queries, ids, aliases, why):
    before = scenario_roots(queries)
    selected, rejected = resolve_selection(before, ids, aliases)
    warnings = ['NAR size is not disk space. No selected roots are removed; no collection runs.',
                'GC policy (keep-outputs, keep-derivations) can change actual eligibility.',
                'Nix observations are not atomic; roots and running processes can change.',
                'Nix may tidy stale internal root records when listing roots.']
    report = dict(excluded_roots=[before[key] for key in sorted(selected)] if not rejected else [],
                  rejected=rejected, snapshot_changed=False, warnings=warnings,
                  why_filter=why, incremental_nar_bytes=None, shared_nar_bytes=None,
                  freed_paths=[], shared_paths=[], why=[], missing_paths=[])
    if rejected:
        return report
    info = queries.path_info({row['target'] for row in before.values()}, recursive=True)
    after = scenario_roots(queries)
    if stable_roots(before) != stable_roots(after):
        report['snapshot_changed'] = True
        warnings.append('GC roots or profile selections changed. Refresh and retry.')
        return report

    # Keep transient targets seen in either sample: process churn should not
    # inflate the estimate. Prefer current aliases for the retention witness.
    def remaining_order(row):
        return (row['status'] == 'transient', row['id'] not in after, row['root'], row['target'])

    remaining_rows = sorted((dict(row, observed_at_snapshot_end=key in after)
                             for key, row in (before | after).items() if key not in selected),
                            key=remaining_order)
    live, starts = reachable(remaining_rows, info)
    excluded, _ = reachable(report['excluded_roots'], info)
    missing = (live.keys() | excluded.keys()) - info.keys()
    report['missing_paths'] = sorted(missing)
    if missing:
        warnings.append(f'{len(missing):,} reachable paths lack metadata; no complete estimate.')

    # The order is breadth-first: a predecessor always precedes its children.
    retained_by = {}
    for path, parent in live.items():
        retained_by[path] = starts[path] if parent is None else retained_by[parent]

    def path_details(paths, retained=False):
        ordered = sorted(paths, key=lambda path: (-info.get(path, (-1,))[0], path))
        return [dict(path=path, nar_bytes=info.get(path, (None,))[0],
                     **({'retained_by': retained_by[path]} if retained else {})) for path in ordered]

    # A missing reference could also point back to an apparently freed path.
    # Don't label any path freed until we know the remaining closure is complete.
    if not missing:
        freed = path_details(excluded.keys() - live.keys())
        report['incremental_nar_bytes'] = sum(row['nar_bytes'] for row in freed)
        report['freed_paths'] = freed
    shared = path_details(excluded.keys() & live.keys(), retained=True)
    report['shared_paths'] = shared
    if not missing:
        report['shared_nar_bytes'] = sum(row['nar_bytes'] for row in shared)

    if why is not None:
        matches = (path for path in live.keys() | excluded.keys() if matches_why(path, why))
        for row in path_details(matches):
            path = row['path']
            row.update(in_excluded_closure=path in excluded, retained_by=retained_by.get(path),
                       chain=[], status='unknown' if missing else 'would be freed')
            if path in live:
                row['status'] = 'retained'
                while path is not None:
                    row['chain'].append(path)
                    path = live[path]
                row['chain'].reverse()
            report['why'].append(row)
    return report


def human_simulation(report, show_all=False, gui=False):
    def label(path):
        return path if show_all else package_name(path)

    def limited(rows, limit, description):
        if not show_all and len(rows) > limit:
            return rows[:limit], [f'  {len(rows) - limit:,} more {description}; use --all or --json.']
        return rows, []

    def retained_root(row):
        alias = row['root']
        return alias if row['observed_at_snapshot_end'] else f'{alias} (seen earlier)'

    lines = ['Read-only Nix root simulation (store references only)']
    lines.extend(report['warnings'])
    if report['rejected'] or report['snapshot_changed']:
        lines.append('No estimate for this selection.')
        rows, extra = limited(report['rejected'], 15, 'rejected selections')
        lines.extend(f'Not excluded: {item}' for item in rows)
        lines.extend(extra)
    else:
        roots = report['excluded_roots']
        if roots:
            size = report['incremental_nar_bytes']
            lines.append(f'Incremental NAR size: {size_label(size)} across {len(report["freed_paths"]):,} '
                         'paths' if size is not None else 'Incremental NAR size: unavailable.')
            lines.append(f'Excluded roots ({len(roots):,}):')
            rows, extra = limited(roots, 5, 'excluded roots')
            lines.extend(f'  {row["root"]}' + (f' -> {row["target"]} (@{row["id"]})' if show_all else '')
                         for row in rows)
            lines.extend(extra)
            for key, title in [('freed_paths', 'Largest newly unrooted packages'),
                               ('shared_paths', 'Largest shared packages (still retained)')]:
                rows, extra = limited(report[key], 8, 'packages')
                if key == 'shared_paths':
                    title += f' — {size_label(report["shared_nar_bytes"])} NAR'
                lines.append(f'{title} ({len(report[key]):,}):')
                for row in rows:
                    suffix = f' — via {retained_root(row["retained_by"])}' if 'retained_by' in row else ''
                    lines.append(f'  {size_label(row["nar_bytes"]):>10}  {label(row["path"])}{suffix}')
                lines.extend(extra)
        if report['why_filter'] is not None:
            rows, extra = limited(report['why'], 6 if gui else 8, 'matches')
            lines.append(f'Why: {report["why_filter"]} ({len(report["why"]):,} matches)')
            for row in rows:
                lines.append(f'  {label(row["path"])}: {row["status"]}')
                if row['retained_by']:
                    lines.append(f'    Remaining root: {retained_root(row["retained_by"])}')
                    chain = list(map(label, row['chain']))
                    if show_all or gui:
                        if gui and len(chain) > 5:
                            chain = chain[:2] + [f'… {len(chain) - 4:,} steps; see --all'] + chain[-2:]
                        lines.extend(f'    -> {step}' for step in chain)
                    else:
                        lines.append(f'    Chain: {" -> ".join(chain)}')
            lines.extend(extra)
        if show_all and report['missing_paths']:
            lines.append('Missing metadata:')
            lines.extend(f'  {path}' for path in report['missing_paths'])
    if gui and len(lines) > 80:
        lines = lines[:79] + ['More details are available from the CLI with --all or --json.']
    if gui and not report['rejected'] and not report['snapshot_changed']:
        for row in report['freed_paths'][:OVERLAY_PATHS]:
            lines.append(f'+FREED {row["path"]}')
        for row in report['shared_paths'][:OVERLAY_PATHS]:
            lines.append(f'+SHARED {row["path"]}')
    return '\n'.join(map(one_line, lines))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--json', action='store_true', help='emit the full report as JSON')
    output.add_argument('--all', action='store_true', help='emit the full report as human-readable text')
    output.add_argument('--gui', action='store_true', help='list selectable roots or preview selected IDs')
    parser.add_argument('--exclude-id', action='append', default=[], metavar='ID',
                        help='simulate excluding a root ID from --gui (repeatable)')
    parser.add_argument('--exclude-root', action='append', default=[], metavar='ABSOLUTE_ALIAS',
                        help='simulate excluding a root by its exact absolute alias (repeatable)')
    parser.add_argument('--why', metavar='PATH_OR_NAME',
                        help='show one remaining root and dependency chain for matching store paths')
    args = parser.parse_args(argv)
    if any(not ROOT_ID.fullmatch(identifier) for identifier in args.exclude_id):
        parser.error('--exclude-id requires a 64-character lowercase hexadecimal ID')
    if any(not alias.startswith('/') for alias in args.exclude_root):
        parser.error('--exclude-root requires an absolute root alias')
    if args.gui and (args.exclude_root or (args.why is not None and not args.exclude_id)):
        parser.error('--gui previews require --exclude-id; use --exclude-root or --why alone outside --gui')
    try:
        queries = NixQueries()
        if args.gui and not args.exclude_id:
            print(chooser(queries))
        elif args.exclude_id or args.exclude_root or args.why is not None:
            report = simulate(queries, args.exclude_id, args.exclude_root, args.why)
            print(json.dumps(report) if args.json else human_simulation(report, args.all, args.gui))
            # The GUI uses stdout as the preview, including actionable stale
            # selection messages. CLI callers can detect a rejected request.
            if not args.gui and (report['rejected'] or report['snapshot_changed']):
                return 1
        else:
            report = collect(queries)
            print(json.dumps(report) if args.json else human(report, args.all))
    except ReportError as error:
        message = f'nix-report: {error}'
        if not (args.json or args.all):
            message = '\n'.join(brief_lines(message.splitlines()))
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
