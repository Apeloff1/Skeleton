"""Native proof storage tests; environment fixtures never qualify Windows.

The real-engine cases run on the actual host and require an actual direct
Godot binary. Set SKELETON_REQUIRE_NATIVE_GODOT=1 to fail rather than skip its
absence. They use fresh projects and check the observed user:// path before
writing, then verify physical timeout exit and temporary-directory cleanup.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from skeleton.forge import playtest
from skeleton.app import windows_first_install as wfi


class NativeEnvironmentContracts(unittest.TestCase):
    def test_windows_child_paths_are_fresh_and_parent_environment_is_unchanged(self):
        before = dict(os.environ)
        observed = []
        with patch.object(playtest.sys, 'platform', 'win32'):
            for _ in range(2):
                with playtest._isolated_native_environment() as env:
                    root = Path(env['SKELETON_FORGE_NATIVE_USERDATA_ROOT'])
                    self.assertEqual(Path(env['APPDATA']), root / 'Roaming')
                    self.assertEqual(Path(env['LOCALAPPDATA']), root / 'Local')
                    self.assertTrue(Path(env['APPDATA']).is_dir())
                    self.assertTrue(Path(env['LOCALAPPDATA']).is_dir())
                    self.assertEqual(env.get('HOME'), before.get('HOME'))
                    self.assertEqual(dict(os.environ), before)
                    observed.append(root)
                self.assertFalse(root.exists())
        self.assertNotEqual(*observed)
        self.assertEqual(dict(os.environ), before)

    def test_unsupported_platform_and_known_console_wrappers_fail_closed(self):
        with patch.object(playtest.sys, 'platform', 'darwin'):
            with self.assertRaises(ValueError):
                with playtest._isolated_native_environment():
                    self.fail('unsupported host admitted')
        with patch.object(playtest.sys, 'platform', 'win32'):
            for name in ['Godot_v4.6-stable_win64_console.exe', 'godot.console.exe']:
                self.assertIn('console-wrapper', playtest._native_run_unavailable_reason(name))
                with self.assertRaises(ValueError):
                    playtest._run([name, '--headless'], Path('.'), 1)
            self.assertIsNone(playtest._native_run_unavailable_reason('Godot_v4.6-stable_win64.exe'))

    def test_installed_headless_checks_receive_temporary_environment_without_global_mutation(self):
        before = dict(os.environ)
        roots = []
        def runner(command, **options):
            env = options['env']
            root = Path(env['SKELETON_FORGE_NATIVE_USERDATA_ROOT'])
            self.assertTrue(root.is_dir())
            self.assertEqual(Path(env['APPDATA']), root / 'Roaming')
            self.assertEqual(dict(os.environ), before)
            roots.append(root)
            raise subprocess.TimeoutExpired(command, options['timeout'], output='fixture timeout')
        with patch.object(playtest.sys, 'platform', 'win32'):
            self.assertEqual(wfi._run_godot(runner, ['godot.exe', '--headless'], Path('.'), 1)[0], 124)
        self.assertTrue(roots)
        self.assertFalse(roots[0].exists())
        self.assertEqual(dict(os.environ), before)


class ActualNativeUserdata(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        binary, _, _ = playtest.resolve_binary()
        if binary is None:
            if os.environ.get('SKELETON_REQUIRE_NATIVE_GODOT') == '1':
                raise AssertionError('actual direct Godot required; no fixture may qualify the target')
            raise unittest.SkipTest('actual Godot unavailable; native isolation not qualified')
        reason = playtest._native_run_unavailable_reason(binary)
        if reason:
            raise AssertionError(reason)
        cls.binary = binary

    def _project(self, root: Path, script: str) -> None:
        root.mkdir()
        (root / 'project.godot').write_text(
            'config_version=5\n[application]\nconfig/name="Forge isolation '+uuid4().hex+'"\n'
            '[rendering]\nrenderer/rendering_method="gl_compatibility"\n', encoding='utf-8')
        (root / 'probe.gd').write_text(script, encoding='utf-8')

    def _command(self, project):
        return [self.binary, '--headless', '--path', str(project), '--script', 'res://probe.gd']

    def test_real_engine_user_directory_write_is_confined_and_cleaned(self):
        script = r'''extends SceneTree
func _initialize() -> void:
    var target: String = ProjectSettings.globalize_path("user://").replace("\\", "/").simplify_path()
    var scope: String = OS.get_environment("APPDATA") if OS.get_name() == "Windows" else OS.get_environment("XDG_DATA_HOME")
    scope = scope.replace("\\", "/").simplify_path().trim_suffix("/")
    var actual: String = target.to_lower() if OS.get_name() == "Windows" else target
    var expected: String = scope.to_lower() if OS.get_name() == "Windows" else scope
    if expected.is_empty() or not actual.begins_with(expected + "/"):
        push_error("USERDATA_PROBE_OUTSIDE_SCOPE")
        quit(2)
        return
    var handle: FileAccess = FileAccess.open("user://skeleton-isolation-probe.txt", FileAccess.WRITE)
    if handle == null:
        quit(3)
        return
    handle.store_string("native-isolation-verified")
    handle.close()
    print("NATIVE_USERDATA_PROBE " + JSON.stringify({"user_directory":target, "pid":OS.get_process_id(), "platform":OS.get_name()}))
    quit(0)
'''
        before = dict(os.environ)
        with tempfile.TemporaryDirectory(prefix='forge-native-probe-project-') as folder:
            project = Path(folder) / 'project'
            self._project(project, script)
            with playtest._isolated_native_environment() as env:
                data = Path(env.get('SKELETON_FORGE_NATIVE_USERDATA_ROOT', env.get('XDG_DATA_HOME')))
                result = subprocess.run(self._command(project), cwd=project, env=env, capture_output=True,
                    text=True, encoding='utf-8', timeout=20, check=False)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                lines = [line.partition(' ')[2] for line in result.stdout.splitlines() if line.startswith('NATIVE_USERDATA_PROBE ')]
                self.assertEqual(len(lines), 1, result.stdout)
                observed = json.loads(lines[0])
                actual = Path(observed['user_directory'])
                self.assertTrue(actual.is_relative_to(data), observed)
                self.assertEqual((actual/'skeleton-isolation-probe.txt').read_text(encoding='utf-8'), 'native-isolation-verified')
                self.assertFalse(playtest.scan_log(result.stdout+result.stderr))
            self.assertFalse(data.exists())
        self.assertEqual(dict(os.environ), before)

    def test_real_direct_engine_timeout_reaps_process_before_userdata_cleanup(self):
        script = '''extends SceneTree
func _initialize() -> void:
    print("NATIVE_TIMEOUT_PID " + str(OS.get_process_id()))
'''
        with tempfile.TemporaryDirectory(prefix='forge-native-timeout-project-') as folder:
            project = Path(folder) / 'project'
            self._project(project, script)
            timed_out = False
            captured = []
            original = playtest._native_environment_at
            def observe(path):
                value = original(path)
                captured.append(Path(value.get('SKELETON_FORGE_NATIVE_USERDATA_ROOT', value.get('XDG_DATA_HOME'))))
                return value
            with patch.object(playtest, '_native_environment_at', observe):
                code, log, timed_out = playtest._run(self._command(project), project, 3)
            self.assertTrue(timed_out, log)
            self.assertEqual(code, -1)
            pids = [int(line.split()[-1]) for line in log.splitlines() if line.startswith('NATIVE_TIMEOUT_PID ')]
            self.assertEqual(len(pids), 1, log)
            pid = pids[0]
            if sys.platform == 'win32':
                import ctypes
                from ctypes import wintypes
                kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                kernel.OpenProcess.restype = wintypes.HANDLE
                kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                handle = kernel.OpenProcess(0x1000 | 0x100000, False, pid)
                if handle:
                    try:
                        self.assertEqual(kernel.WaitForSingleObject(handle, 0), 0, 'actual engine still alive after timeout')
                    finally:
                        kernel.CloseHandle(handle)
                else:
                    self.assertEqual(ctypes.get_last_error(), 87, 'native exit remains unknown')
            else:
                self.assertFalse(Path('/proc/'+str(pid)).exists(), 'actual engine still alive after timeout')
            self.assertTrue(captured)
            self.assertTrue(all(not path.exists() for path in captured))

    @unittest.skipUnless(sys.platform == 'win32', 'requires actual Windows engine, never an environment mock')
    def test_actual_windows_smoke_guard_requires_fresh_scope_binding(self):
        from skeleton.forge.playable_runtime import _NATIVE_USERDATA_GD
        script = '''extends SceneTree
func _initialize() -> void:
    print("NATIVE_WINDOWS_GUARD " + str(_native_userdata_isolated()))
    quit(0)
''' + _NATIVE_USERDATA_GD
        with tempfile.TemporaryDirectory(prefix='forge-native-guard-project-') as folder:
            project = Path(folder) / 'project'
            self._project(project, script)
            with playtest._isolated_native_environment() as env:
                positive = subprocess.run(self._command(project), cwd=project, env=env, capture_output=True,
                    text=True, encoding='utf-8', timeout=20, check=False)
                self.assertEqual(positive.returncode, 0, positive.stdout+positive.stderr)
                self.assertIn('NATIVE_WINDOWS_GUARD true', positive.stdout)
                missing = dict(env)
                missing.pop('SKELETON_FORGE_NATIVE_USERDATA_ROOT')
                negative = subprocess.run(self._command(project), cwd=project, env=missing, capture_output=True,
                    text=True, encoding='utf-8', timeout=20, check=False)
                self.assertEqual(negative.returncode, 0, negative.stdout+negative.stderr)
                self.assertIn('NATIVE_WINDOWS_GUARD false', negative.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
