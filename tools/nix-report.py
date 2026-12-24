#!/usr/bin/env python3
"""Inspect Nix GC eligibility and live roots without running garbage collection.

NAR sizes describe serialized store objects, not physical disk allocation.
The commands are separate observations, not an atomic snapshot of the store.
In JSON, profile_generations and other_roots refer to root_targets by store path.
Unique bytes are not a removal estimate: aliases and GC policies can pin paths.
GC eligible NAR bytes cover only paths with Nix size metadata; print-dead can
also list unregistered paths such as leftover lock files.
"""

import argparse
from collections import defaultdict
import json
import os
import re
import subprocess
import sys


# Leave room for the environment and fixed command arguments.
BATCH_BYTES = 64 * 1024
BATCH_PATHS = 1024
TIMEOUT = 180
STORE_PATH = re.compile(r'/+(?:[^/\r\n]+/)*[0-9a-z]{32}-[a-zA-Z0-9+._?=-]+\Z')
GENERATION = re.compile(r'(.+)-([0-9]+)-link\Z')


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


def find_profiles(roots):
    state_dir = os.environ.get('NIX_STATE_DIR', '/nix/var/nix')
    system_profiles = os.path.join(state_dir, 'profiles') + '/'
    xdg_state = os.environ.get('XDG_STATE_HOME') or os.path.expanduser('~/.local/state')
    user_profiles = os.path.join(xdg_state, 'nix', 'profiles') + '/'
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
        if not (active or profile.startswith((system_profiles, user_profiles))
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    output = parser.add_mutually_exclusive_group()
    output.add_argument('--json', action='store_true', help='emit the full report as JSON')
    output.add_argument('--all', action='store_true', help='emit the full report as human-readable text')
    args = parser.parse_args(argv)
    try:
        report = collect(NixQueries())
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
