"""Tests for nix-report with native command and store graph fixtures."""

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('nix_report', Path(__file__).with_name('nix-report.py'))
reporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporter)


def store(number, name='fixture'):
    return f'/nix/store/{number:032d}-{name}'


def metadata(size, *references):
    return dict(narSize=size, references=list(references))


class FakeNix:
    """Serve path-info metadata with Nix's recursive and missing-path semantics."""

    def __init__(self, roots='', dead='', info=None, legacy=False):
        self.roots, self.dead, self.info, self.legacy = roots, dead, info or {}, legacy
        self.commands = []

    def __call__(self, command):
        self.commands.append(command)
        if command == ['nix-store', '--gc', '--print-roots']:
            stdout = self.roots
        elif command == ['nix-store', '--gc', '--print-dead']:
            stdout = self.dead
        elif command[:6] == ['nix', '--offline', '--extra-experimental-features', 'nix-command',
                             'path-info', '--json']:
            if self.legacy and '--json-format' in command:
                return subprocess.CompletedProcess(command, 1, '', "unrecognised flag '--json-format'")
            queue = [path for path in command if path.startswith('/')]
            data = {}
            while queue:
                path = queue.pop()
                if path in data:
                    continue
                data[path] = self.info.get(path)
                if '--recursive' in command and data[path]:
                    queue.extend(data[path]['references'])
            stdout = json.dumps(data if not self.legacy else [
                dict(path=path, **row) if row else dict(path=path, valid=False)
                for path, row in data.items()])
        else:
            raise AssertionError(f'Unexpected Nix command: {command}')
        return subprocess.CompletedProcess(command, 0, stdout, '')

    def collect(self):
        return reporter.collect(reporter.NixQueries(self))


class NixReportTests(unittest.TestCase):
    def test_profiles_other_roots_and_gc_sizes(self):
        current, old, other, smaller, shared, leaf, dead, lock = [store(n) for n in range(8)]
        with tempfile.TemporaryDirectory() as tmp:
            # Current selection deliberately is not the highest numbered link.
            profile = Path(tmp, 'custom')
            selected, rollback = f'{profile}-11-link', f'{profile}-12-link'
            profile.symlink_to(Path(selected).name)
            roots = (f'"{selected}" -> {current}\n{rollback} -> {old}\n'
                     f'"/run/current-system" -> {current}\n'
                     f'/proc/123/maps -> {current}\n/proc/123/maps -> {other}\n'
                     f'/some root -> with arrow -> {other}\n'
                     f'/some root -> with arrow -> {other}\n'
                     f'/small-result -> {smaller}\n')
            cli = FakeNix(roots, f'{dead}\n{lock}\n{dead}\n', {
                current: metadata(100, shared, current),  # Nix permits self references.
                old: metadata(200, shared, leaf),
                other: metadata(300, shared),
                smaller: metadata(5),
                shared: metadata(50),
                leaf: metadata(25),
                dead: metadata(900, shared),  # A dead path's live refs are not dead bytes.
            })
            result = cli.collect()
        self.assertEqual(result['root_count'], 7)
        self.assertEqual(result['other_roots'], [other, smaller])
        self.assertEqual([(row['generation'], row['status'], row['target'])
                          for row in result['profile_generations']],
                         [(12, 'old', old), (11, 'active', current)])
        current_data = result['root_targets'][current]
        self.assertEqual(set(current_data['aliases']), {'/run/current-system', selected, '/proc/123/maps'})
        self.assertEqual(current_data['aliases'][-1], '/proc/123/maps')
        self.assertEqual(current_data['closure_nar_bytes'], 150)
        self.assertEqual(current_data['shared_nar_bytes'], 50)
        self.assertEqual(current_data['unique_nar_bytes'], 100)
        self.assertEqual(result['root_targets'][old]['closure_nar_bytes'], 275)
        self.assertEqual(result['root_targets'][old]['unique_nar_bytes'], 225)
        self.assertEqual(result['gc']['eligible_nar_bytes'], 900)
        self.assertEqual(result['gc']['eligible_path_count'], 2)
        self.assertEqual(result['gc']['sized_path_count'], 1)
        self.assertEqual(result['gc']['paths'], [dict(path=dead, nar_bytes=900),
                                                 dict(path=lock, nar_bytes=None)])
        self.assertEqual(len(cli.commands), 4)
        self.assertEqual(set(cli.commands[2][-4:]), {current, old, other, smaller})
        self.assertIn('--recursive', cli.commands[2])
        self.assertNotIn('--recursive', cli.commands[3])
        self.assertNotIn('--all', cli.commands[2])

    def test_two_generations_can_alias_one_target(self):
        path, other = store(1), store(2)
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp, 'profile')
            profile.symlink_to('profile-4-link')
            fake = FakeNix(f'{profile}-4-link -> {path}\n{profile}-5-link -> {path}\n'
                           f'/result -> {other}\n', info={path: metadata(100), other: metadata(50)})
            report = fake.collect()
        self.assertEqual([row['status'] for row in report['profile_generations']], ['old', 'active'])
        self.assertEqual(report['root_targets'][path]['unique_nar_bytes'], 100)
        output = reporter.human(report)
        self.assertIn('same target: old', output)
        self.assertEqual(output.count('100 B'), 2)  # One row: total and unique columns.

    def test_unreadable_standard_profile_is_unknown_but_not_an_other_root(self):
        path = store(1)
        root = '/nix/var/nix/profiles/test-does-not-exist-1-link'
        with patch.dict(os.environ, NIX_STATE_DIR='/nix/var/nix'), \
                patch.object(os, 'readlink', side_effect=PermissionError):
            report = FakeNix(f'{root} -> {path}\n', info={path: metadata(7)}).collect()
        self.assertEqual(report['profile_generations'][0]['status'], 'unknown')
        self.assertEqual(report['other_roots'], [])

    def test_shared_paths_include_a_root_that_is_another_roots_dependency(self):
        a, b = store(1), store(2)
        data, missing = reporter.live_sizes({a: {'/a'}, b: {'/b'}}, {a: (10, [b]), b: (20, [])})
        self.assertFalse(missing)
        self.assertEqual(data[a]['shared_nar_bytes'], 20)
        self.assertEqual(data[b]['unique_nar_bytes'], 0)

    def test_incomplete_live_metadata_is_not_zero_and_next_read_recovers(self):
        a, b, ref = store(1), store(2), store(3)
        fake = FakeNix(f'/a -> {a}\n/b -> {b}\n', f'{a}\n',
                       {a: metadata(10, ref), b: metadata(20)})
        report = fake.collect()
        self.assertEqual(report['missing_live_paths'], [ref])
        self.assertEqual(report['other_roots'], [b, a])
        self.assertIsNone(report['root_targets'][a]['closure_nar_bytes'])
        self.assertEqual(report['root_targets'][b]['closure_nar_bytes'], 20)
        self.assertIsNone(report['root_targets'][b]['unique_nar_bytes'])
        self.assertIn('both live and dead', ' '.join(report['warnings']))
        fake.dead = ''
        fake.info[ref] = metadata(30)
        report = fake.collect()
        self.assertFalse(report['warnings'])
        self.assertEqual(report['other_roots'], [a, b])
        self.assertEqual(report['root_targets'][a]['unique_nar_bytes'], 40)

    def test_many_aliases_and_long_arguments_are_bounded(self):
        targets = [store(i, 'x' * 210) for i in range(1300)]
        roots = ''.join(f'/root/{i} -> {targets[i % len(targets)]}\n' for i in range(13000))
        cli = FakeNix(roots, info={path: metadata(1) for path in targets}, legacy=True)
        result = cli.collect()
        self.assertEqual(result['root_count'], 13000)
        self.assertEqual(len(result['root_targets']), 1300)
        calls = [call for call in cli.commands if call[0] == 'nix']
        self.assertLess(len(calls), 10)
        self.assertEqual(sum('--json-format' in call for call in calls), 1)
        queried = [path for call in calls[1:] for path in call if path.startswith('/')]
        self.assertEqual(sorted(queried), targets)
        for call in calls:
            paths = [path for path in call if path.startswith('/')]
            self.assertLessEqual(len(paths), reporter.BATCH_PATHS)
            self.assertLessEqual(sum(len(os.fsencode(path)) + 9 for path in paths), reporter.BATCH_BYTES)

    def test_default_and_full_text_limits(self):
        basename = 'dashboard-' + 'long-path-' * 12
        targets = [store(i) for i in range(120)]
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp, basename)
            profile.symlink_to(f'{basename}-1-link')
            roots = ''.join(f'{profile}-{i}-link -> {target}\n'
                            for i, target in enumerate(targets[:50]))
            roots += ''.join(f'/result-{basename}-{i}\u2028odd -> {target}\n'
                             for i, target in enumerate(targets[50:]))
            result = FakeNix(roots, f'{store(200)}\n', {path: metadata(1) for path in targets}).collect()
        brief = reporter.human(result).splitlines()
        full = reporter.human(result, True).splitlines()
        self.assertEqual(len(brief), 80)
        self.assertLessEqual(max(map(len, brief)), 85)
        self.assertTrue(any('active' in line and '1-link' in line for line in brief))
        self.assertTrue(any('more generations' in line for line in brief))
        self.assertTrue(any('more targets' in line for line in brief))
        self.assertGreater(len(full), 80)
        self.assertGreater(max(map(len, full)), 85)
        self.assertTrue(any(f'/result-{basename}-69\\u2028odd' in line for line in full))
        self.assertTrue(any(store(200) in line for line in full))
        self.assertFalse(any('more targets' in line for line in full))

    def test_quoted_roots_and_malformed_output(self):
        target = store(1)
        self.assertEqual(reporter.parse_roots(f'"/an \\"odd\\" \\\\ link" -> {target}\n'),
                         {target: {'/an "odd" \\ link'}})
        with self.assertRaises(reporter.ReportError):
            reporter.parse_roots('unexpected output')
        with self.assertRaises(reporter.ReportError):
            reporter.parse_path_info('{broken}')
        with self.assertRaises(reporter.ReportError):
            reporter.parse_path_info(json.dumps({target: metadata(True)}))

    def test_json_main_and_command_failure(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            with patch.object(reporter, 'NixQueries', return_value=reporter.NixQueries(FakeNix())):
                self.assertEqual(reporter.main(['--json']), 0)
            failed = reporter.NixQueries(lambda cmd: subprocess.CompletedProcess(cmd, 1, '', 'denied'))
            with patch.object(reporter, 'NixQueries', return_value=failed):
                self.assertEqual(reporter.main(['--json']), 1)
        result = json.loads(out.getvalue())  # Failure never adds partial JSON to stdout.
        self.assertEqual(result['gc']['eligible_nar_bytes'], 0)
        self.assertIn('--print-roots: denied', err.getvalue())

    def test_default_failure_fits_the_gui(self):
        diagnostic = '\n'.join('x' * 200 for _ in range(90))
        err = io.StringIO()
        failed = reporter.NixQueries(lambda cmd: subprocess.CompletedProcess(cmd, 1, '', diagnostic))
        with contextlib.redirect_stderr(err), patch.object(reporter, 'NixQueries', return_value=failed):
            self.assertEqual(reporter.main([]), 1)
        lines = err.getvalue().splitlines()
        self.assertEqual(len(lines), 80)
        self.assertLessEqual(max(map(len, lines)), 85)


class NixSimulationTests(unittest.TestCase):
    def cli(self, fake, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                patch.object(reporter, 'NixQueries', return_value=reporter.NixQueries(fake)):
            try:
                status = reporter.main(args)
            except SystemExit as error:
                status = error.code
        return status, out.getvalue(), err.getvalue()

    def test_union_aliases_shared_cycles_and_retention_chain(self):
        a, b, live, bridge, shared, overlap, leaf, unrelated = [store(i, name) for i, name in enumerate(
            ('alpha', 'beta', 'live', 'bridge', 'shared-lib', 'overlapping', 'leaf', 'unrelated'))]
        fake = FakeNix(f'/a -> {a}\n/a-copy -> {a}\n/b -> {b}\n/keep -> {live}\n', f'{unrelated}\n', {
            a: metadata(10, overlap, shared), b: metadata(20, overlap, shared),
            overlap: metadata(30, leaf), leaf: metadata(40, overlap),
            live: metadata(50, bridge), bridge: metadata(60, shared), shared: metadata(70, bridge),
            unrelated: metadata(999),
        })
        aid = hashlib.sha256(os.fsencode('/a') + b'\0' + os.fsencode(a)).hexdigest()
        self.assertEqual(reporter.root_id('/a', a), aid)
        self.assertNotEqual(reporter.root_id('/a-copy', a), aid)
        self.assertNotEqual(reporter.root_id('/a', b), aid)
        status, out, err = self.cli(fake, '--json', '--exclude-id', aid, '--why', a)
        self.assertEqual((status, err), (0, ''))
        alias_only = json.loads(out)
        self.assertEqual(alias_only['incremental_nar_bytes'], 0)
        self.assertEqual(alias_only['why'][0]['retained_by']['root'], '/a-copy')
        self.assertEqual(alias_only['why'][0]['chain'], [a])
        self.assertEqual(alias_only['shared_nar_bytes'], 210)  # Includes the bridge via the cycle.
        fake.commands.clear()
        args = ('--exclude-id', aid, '--exclude-id', reporter.root_id('/a-copy', a),
                '--exclude-root', '/a', '--exclude-root', '/b', '--why', 'SHARED-LIB')
        status, out, err = self.cli(fake, '--json', *args)
        self.assertEqual((status, err), (0, ''))
        report = json.loads(out)
        self.assertEqual(len(report['excluded_roots']), 3)
        self.assertEqual(report['incremental_nar_bytes'], 100)
        self.assertEqual(report['shared_nar_bytes'], 130)
        self.assertEqual([row['path'] for row in report['freed_paths']], [leaf, overlap, b, a])
        self.assertEqual([row['path'] for row in report['shared_paths']], [shared, bridge])
        self.assertEqual(report['why'][0]['chain'], [live, bridge, shared])
        self.assertEqual(report['why'][0]['retained_by']['root'], '/keep')
        self.assertEqual(report['why'][0]['status'], 'retained')
        self.assertEqual(fake.commands[0], ['nix-store', '--gc', '--print-roots'])
        self.assertEqual(fake.commands[2], fake.commands[0])
        self.assertIn('--recursive', fake.commands[1])
        self.assertEqual(len(fake.commands), 3)
        self.assertNotIn(unrelated, fake.commands[1])
        status, out, err = self.cli(fake, '--all', *args)
        self.assertEqual((status, err), (0, ''))
        for fragment in ('Incremental NAR size: 100 B', 'Remaining root: /keep', f'-> {bridge}',
                         f'-> {shared}', 'keep-derivations', a, leaf):
            self.assertIn(fragment, out)
        status, out, err = self.cli(fake, '--why', 'leaf')
        self.assertEqual((status, err), (0, ''))
        self.assertIn('leaf: retained', out)
        self.assertNotIn('Excluded roots', out)
        status, out, _ = self.cli(fake, '--exclude-root', '/b', '--why', b)
        self.assertEqual(status, 0)
        self.assertIn('beta: would be freed', out)
        status, out, err = self.cli(fake, '--gui', '--exclude-id', aid,
                                    '--exclude-id', reporter.root_id('/a-copy', a),
                                    '--exclude-id', reporter.root_id('/b', b), '--why', 'shared-lib')
        self.assertEqual((status, err), (0, ''))
        self.assertIn('    -> live\n    -> bridge\n    -> shared-lib\n', out)
        self.assertNotRegex(out, r'(?m)^@')

    def test_chooser_order_and_protected_root_types(self):
        path, other, missing = store(1), store(2), store(3)
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp, 'custom')
            profile.symlink_to('custom-4-link')
            old, active = f'{profile}-5-link', f'{profile}-4-link'
            unknown = f'{tmp}/unknown-12-link'
            root = '/! result with space\u2028and separator'
            roots = (f'{root} -> {other}\n{old} -> {path}\n{active} -> {path}\n'
                     f'{unknown} -> {other}\n/proc/321/maps -> {other}\n/proc/321/maps -> {path}\n'
                     f'{{temp:123}} -> {other}\n/run/current-system -> {path}\n'
                     f'/nix/var/nix/gcroots/booted-system -> {path}\n/run/runtime -> {path}\n'
                     f'/nix/var/nix/temproots/123 -> {path}\n{profile} -> {path}\n'
                     f'/nix/var/nix/profiles/direct-profile -> {path}\n'
                     f'/ambiguous -> {path}\n/ambiguous -> {other}\n/missing -> {missing}\n')
            fake = FakeNix(roots, info={path: metadata(42), other: metadata(51)})
            with patch.dict(os.environ, NIX_STATE_DIR='/nix/var/nix'):
                status, out, err = self.cli(fake, '--gui')
                self.assertEqual((status, err), (0, ''))
                lines = out.splitlines()
                self.assertEqual(len(lines), 2)
                self.assertEqual(lines[0], f'@{reporter.root_id(old, path)} old | 42 B NAR closure | {old}')
                self.assertEqual(lines[1], f'@{reporter.root_id(root, other)} root | 51 B NAR closure | '
                                 '/! result with space\\u2028and separator')
                status, out, err = self.cli(fake, '--gui', '--exclude-id', reporter.root_id(old, path))
                self.assertEqual((status, err), (0, ''))
                self.assertIn('Incremental NAR size: unavailable.', out)
                self.assertIn('still retained', out)
                self.assertNotRegex(out, r'(?m)^@')
                for alias in (active, str(profile), unknown, '/proc/321/maps', '/run/current-system',
                              '/nix/var/nix/gcroots/booted-system', '/run/runtime', '/ambiguous',
                              '/nix/var/nix/temproots/123', '/nix/var/nix/profiles/direct-profile'):
                    with self.subTest(alias=alias):
                        status, out, err = self.cli(fake, '--exclude-root', alias, '--exclude-root', old)
                        self.assertEqual((status, err), (1, ''))
                        self.assertIn('cannot be excluded', out)
                        self.assertIn('No estimate', out)

    def test_selection_validation_and_stale_ids_after_target_change(self):
        a, b = store(1), store(2)
        fake = FakeNix(f'/root -> {b}\n', info={b: metadata(20)})
        for args in (('--exclude-id', 'ABC'), ('--exclude-root', 'root'),
                     ('--gui', '--exclude-root', '/root'), ('--gui', '--why', 'root')):
            status, out, err = self.cli(fake, *args)
            self.assertEqual((status, out), (2, ''))
            self.assertIn('error:', err)
        self.assertEqual(fake.commands, [])
        stale_id = reporter.root_id('/root', a)
        status, out, err = self.cli(fake, '--json', '--exclude-id', stale_id, '--exclude-root', '/root')
        self.assertEqual((status, err), (1, ''))
        result = json.loads(out)
        self.assertIsNone(result['incremental_nar_bytes'])
        self.assertEqual(result['excluded_roots'], [])
        self.assertIn('not found', result['rejected'][0])
        for args in (('--exclude-id', stale_id), ('--exclude-root', '/stale')):
            status, out, err = self.cli(fake, *args)
            self.assertEqual((status, err), (1, ''))
            self.assertIn('refresh', out)
        status, out, err = self.cli(fake, '--gui', '--exclude-id', stale_id)
        self.assertEqual((status, err), (0, ''))
        self.assertIn('No estimate', out)
        self.assertNotRegex(out, r'(?m)^@')
        status, out, err = self.cli(fake, '--gui', '--exclude-id', reporter.root_id('/root', b))
        self.assertEqual((status, err), (0, ''))
        self.assertIn('Incremental NAR size: 20 B', out)

    def test_profiles_and_persistent_roots_changing_mid_snapshot(self):
        a, b = store(1), store(2)
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp, 'profile')
            old = f'{profile}-1-link'
            profile.symlink_to('profile-2-link')
            fake = FakeNix(f'{old} -> {a}\n{profile}-2-link -> {b}\n',
                           info={a: metadata(10), b: metadata(20)})

            def switch(command):
                result = fake(command)
                if command[0] == 'nix':
                    profile.unlink()
                    profile.symlink_to('profile-1-link')
                return result

            status, out, err = self.cli(switch, '--json', '--exclude-root', old)
            self.assertEqual((status, err), (1, ''))
            report = json.loads(out)
            self.assertTrue(report['snapshot_changed'])
            self.assertIsNone(report['incremental_nar_bytes'])
            self.assertEqual(report['freed_paths'], [])
            self.assertIn('Refresh', ' '.join(report['warnings']))
            status, out, err = self.cli(fake, '--exclude-root', old)
            self.assertEqual((status, err), (1, ''))
            self.assertIn('is active', out)

        fake.roots = f'/root -> {a}\n'

        def retarget(command):
            result = fake(command)
            if command[0] == 'nix':
                fake.roots = f'/root -> {b}\n'
            return result

        status, out, err = self.cli(retarget, '--gui')
        self.assertEqual((status, err), (0, ''))
        self.assertIn('changed', out)
        self.assertNotRegex(out, r'(?m)^@')

    def test_transient_changes_are_kept_and_missing_metadata_fails_closed(self):
        a, b, c = store(1), store(2), store(3)
        fake = FakeNix(f'/a -> {a}\n/proc/1/exe -> {b}\n', info={a: metadata(10, b), b: metadata(20)})

        def churn(command):
            result = fake(command)
            if command[0] == 'nix':
                fake.roots = f'/a -> {a}\n/proc/2/exe -> {b}\n{{temp:3}} -> {c}\n'
            return result

        status, out, err = self.cli(churn, '--json', '--exclude-root', '/a', '--why', b)
        self.assertEqual((status, err), (0, ''))
        report = json.loads(out)
        self.assertFalse(report['snapshot_changed'])
        self.assertEqual(report['missing_paths'], [c])
        self.assertIsNone(report['incremental_nar_bytes'])
        self.assertEqual(report['freed_paths'], [])
        self.assertEqual(report['why'][0]['retained_by']['root'], '/proc/2/exe')
        self.assertEqual(report['why'][0]['chain'], [b])
        self.assertTrue(report['why'][0]['retained_by']['observed_at_snapshot_end'])
        fake.roots = f'/a -> {a}\n/proc/1/exe -> {b}\n'

        def disappear(command):
            result = fake(command)
            if command[0] == 'nix':
                fake.roots = f'/a -> {a}\n'
            return result

        status, out, err = self.cli(disappear, '--json', '--exclude-root', '/a', '--why', b)
        self.assertEqual((status, err), (0, ''))
        report = json.loads(out)
        self.assertEqual(report['incremental_nar_bytes'], 10)
        self.assertEqual(report['why'][0]['retained_by']['root'], '/proc/1/exe')
        self.assertFalse(report['why'][0]['retained_by']['observed_at_snapshot_end'])
        fake.roots = f'/a -> {a}\n/proc/2/exe -> {b}\n{{temp:3}} -> {c}\n'
        fake.info[c] = metadata(30, a)
        status, out, _ = self.cli(fake, '--json', '--exclude-root', '/a')
        self.assertEqual(status, 0)
        report = json.loads(out)
        self.assertEqual(report['missing_paths'], [])
        self.assertEqual(report['incremental_nar_bytes'], 0)
        self.assertEqual(report['shared_nar_bytes'], 30)

    def test_chooser_caps_lines_and_utf8_bytes_and_preview_never_lists_rows(self):
        path = store(1)
        for stem in ('x', '🌿' * 120):
            with self.subTest(width=len(stem)):
                aliases = [f'/{stem}-{i}' for i in range(5500)]
                fake = FakeNix(''.join(f'{alias} -> {path}\n' for alias in aliases), info={path: metadata(1)})
                status, out, err = self.cli(fake, '--gui')
                self.assertEqual((status, err), (0, ''))
                lines = out.splitlines()
                self.assertLessEqual(len(lines), 5000)
                self.assertLessEqual(len(out.encode('utf-8')), 850_000)
                self.assertTrue(lines[-1].startswith('More roots'))
                self.assertTrue(all(re.match(r'^@[0-9a-f]{64} ', row) for row in lines[:-1]))
                if stem == 'x':
                    self.assertEqual(len(lines), 5000)
                else:
                    self.assertGreater(len(out.encode('utf-8')), 849_000)
                options = [arg for row in lines[:150] for arg in ('--exclude-id', row.split()[0][1:])]
                status, out, err = self.cli(fake, '--gui', *options)
                self.assertEqual((status, err), (0, ''))
                self.assertNotRegex(out, r'(?m)^@')
                self.assertLessEqual(len(out.splitlines()), 80)
                self.assertIn('Incremental NAR size: 0 B', out)

    def test_gui_preview_emits_overlay_markers_prioritized_and_capped(self):
        # Build > OVERLAY_PATHS freed paths plus one shared path.
        total_freed = reporter.OVERLAY_PATHS + 25
        shared = store(total_freed + 10, 'shared-lib')
        keep = store(total_freed + 11, 'keep-root')
        freed_nodes = [store(i, f'pkg-{i}') for i in range(total_freed)]
        info = {keep: metadata(10, shared), shared: metadata(500)}
        # Assign ascending sizes so largest paths have the highest indices.
        for i, path in enumerate(freed_nodes):
            refs = [freed_nodes[i + 1]] if i + 1 < total_freed else [shared]
            info[path] = metadata((i + 1) * 10, *refs)
        root_target = freed_nodes[0]
        fake = FakeNix(f'/old -> {root_target}\n/keep -> {keep}\n', info=info)
        old_id = reporter.root_id('/old', root_target)

        status, out, err = self.cli(fake, '--gui', '--exclude-id', old_id)
        self.assertEqual((status, err), (0, ''))
        self.assertNotRegex(out, r'(?m)^@')
        lines = out.splitlines()
        freed_lines = [line for line in lines if line.startswith('+FREED ')]
        shared_lines = [line for line in lines if line.startswith('+SHARED ')]
        human_lines = [line for line in lines if not line.startswith(('+FREED ', '+SHARED '))]
        self.assertLessEqual(len(human_lines), 80)
        self.assertEqual(len(freed_lines), reporter.OVERLAY_PATHS)
        self.assertEqual(freed_lines[0], f'+FREED {freed_nodes[-1]}')
        self.assertEqual(freed_lines[-1], f'+FREED {freed_nodes[total_freed - reporter.OVERLAY_PATHS]}')
        self.assertEqual(shared_lines, [f'+SHARED {shared}'])

        # Non-GUI modes must never emit overlay marker lines.
        for mode_args in (('--exclude-root', '/old'), ('--all', '--exclude-root', '/old')):
            status, cli_out, err = self.cli(fake, *mode_args)
            self.assertEqual((status, err), (0, ''))
            self.assertNotIn('+FREED ', cli_out)
            self.assertNotIn('+SHARED ', cli_out)

        status, json_out, err = self.cli(fake, '--json', '--exclude-root', '/old')
        self.assertEqual((status, err), (0, ''))
        payload = json.loads(json_out)
        self.assertEqual(len(payload['freed_paths']), total_freed)
        self.assertEqual([row['path'] for row in payload['shared_paths']], [shared])

        # Rejected --gui previews must never emit overlay markers.
        stale = reporter.root_id('/old', store(99999, 'stale'))
        status, rej_out, err = self.cli(fake, '--gui', '--exclude-id', stale)
        self.assertEqual((status, err), (0, ''))
        self.assertNotIn('+FREED ', rej_out)
        self.assertNotIn('+SHARED ', rej_out)


if __name__ == '__main__':
    unittest.main()
