"""Managed probe upgrades through the actual workflow, locks and saved Run snapshots."""

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_rehost
from rehost import support
from rehost.runner import execute_case
from rehost.storage import WriterBusy, exclusive
from rehost.workflow import continue_analysis, start
from utils.records import read_json, write_json


OLD_PROBE = 'package lightre.support;\npublic final class ProbeJni { /* old tool helper */ }\n'
NEW_PROBE = 'package lightre.support;\npublic final class ProbeJni { /* new tool helper */ }\n'


def sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


class ProbeSupportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='lightre-probe-upgrade-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.harness = self.root / 'harness'
        self.harness.mkdir()
        self.source = self.root / 'ProbeJni.java'
        self.source.write_text(NEW_PROBE, encoding='utf-8')
        self.enterContext(patch.object(support, 'PROBE_SOURCE', self.source))
        self.enterContext(patch.object(support, 'LEGACY_PROBE_SHA256', frozenset({sha(OLD_PROBE)})))

    def sync(self, **options):
        with exclusive(None, self.harness):
            return support.sync_support(self.harness, **options)

    def helper(self, body=OLD_PROBE):
        target = self.harness / 'src/main/java/lightre/support/ProbeJni.java'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding='utf-8')
        return target

    def test_unrelated_projects_are_untouched_and_generated_projects_get_the_helper(self):
        self.assertEqual(self.sync(), [])
        self.assertFalse((self.harness / 'src').exists())
        result = self.sync(install=True)
        self.assertEqual([entry['status'] for entry in result], ['installed'])
        self.assertEqual((self.harness / result[0]['path']).read_text(), NEW_PROBE)
        self.assertEqual(self.sync()[0]['status'], 'current')
        self.assertFalse(support.support_updates(self.harness))

    def test_known_legacy_copy_updates_with_exact_backup_and_idempotent_manifest(self):
        helper = self.helper()
        self.assertTrue(support.support_updates(self.harness))
        self.assertFalse((self.harness / '.lightre-support.json').exists(),
                         'checking for updates must not mutate the project')
        result = self.sync()
        self.assertEqual([entry['status'] for entry in result], ['updated'])
        self.assertEqual(helper.read_text(), NEW_PROBE)
        backup = self.harness / '.lightre-support-backups' / (sha(OLD_PROBE) + '.java')
        self.assertEqual(backup.read_text(), OLD_PROBE)
        manifest = (self.harness / '.lightre-support.json').read_bytes()
        self.assertEqual(self.sync()[0]['status'], 'current')
        self.assertEqual((self.harness / '.lightre-support.json').read_bytes(), manifest)
        self.assertFalse(support.support_updates(self.harness))

    def test_registered_future_updates_work_and_customized_copies_remain_owned_by_harness(self):
        installed = self.sync(install=True)
        helper = self.harness / installed[0]['path']
        next_probe = NEW_PROBE + '// next version\n'
        self.source.write_text(next_probe, encoding='utf-8')
        self.assertTrue(support.support_updates(self.harness))
        self.assertEqual(self.sync()[0]['status'], 'updated')
        self.assertEqual(helper.read_text(), next_probe)
        self.assertEqual((self.harness / '.lightre-support-backups' /
                          (sha(NEW_PROBE) + '.java')).read_text(), NEW_PROBE)
        customized = next_probe + '// target-specific customization\n'
        helper.write_text(customized, encoding='utf-8')
        self.source.write_text(NEW_PROBE + '// newer release\n', encoding='utf-8')
        self.assertFalse(support.support_updates(self.harness))
        self.assertEqual(self.sync()[0]['status'], 'customized')
        self.assertEqual(helper.read_text(), customized)
        self.assertEqual(self.sync()[0]['status'], 'customized',
                         'a customized copy must never become registered for replacement')

    def test_unregistered_customizations_and_symlink_destinations_are_preserved(self):
        customized = OLD_PROBE + '// target-specific behavior\n'
        helper = self.helper(customized)
        self.assertEqual(self.sync()[0]['status'], 'customized')
        self.assertEqual(helper.read_text(), customized)
        outside = self.root / 'outside.java'
        outside.write_text(OLD_PROBE, encoding='utf-8')
        helper.unlink()
        helper.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, 'symlink'):
            self.sync()
        self.assertEqual(outside.read_text(), OLD_PROBE)


class ProbeUpgradeWorkflowTests(unittest.TestCase):
    def setUp(self):
        # Reuse the isolated files and fake processes, without inheriting its tests.
        self.fixture = test_rehost.RehostTests(methodName='runTest')
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.directory = self.fixture.directory
        self.old_source = self.fixture.root / 'old-tool-ProbeJni.java'
        self.old_source.write_text(OLD_PROBE, encoding='utf-8')
        self.fixture.tool('codex', '''
from pathlib import Path
prompt = sys.stdin.read()
assert Path('src/main/java/lightre/support/ProbeJni.java').is_file()
source = Path('src/main/java/lightre/RehostHarness.java')
source.parent.mkdir(parents=True, exist_ok=True)
source.write_text('FIXED_ENV')
Path(sys.argv[sys.argv.index('-o') + 1]).write_text('Generated target entry; pending external check.')
print('{"type":"turn.completed"}')
''')

    def old_task(self):
        with patch.object(support, 'PROBE_SOURCE', self.old_source):
            state = start(self.directory, description='Investigate the fixed input',
                          inputs=[self.fixture.seed], max_rounds=1)
        self.assertEqual(state['status'], 'observed', state)
        config = read_json(self.directory / 'harness.json')
        harness = Path(config['path'])
        self.assertEqual((harness / 'src/main/java/lightre/support/ProbeJni.java').read_text(), OLD_PROBE)
        return state, config, harness

    def test_finished_task_resumes_with_current_probe_but_saved_run_replays_its_original_copy(self):
        first, config, harness = self.old_task()
        old_run = Path(read_json(first['latest_verification'])['runs'][0]['run'])
        old_helper = old_run / 'harness/src/main/java/lightre/support/ProbeJni.java'
        old_manifest = (old_run / 'manifest.json').read_bytes()
        self.assertEqual(old_helper.read_text(), OLD_PROBE)
        before = len(list((self.directory / 'runs').iterdir()))
        with patch('rehost.workflow.run_blocking', side_effect=AssertionError('upgrade should verify before asking the model')):
            resumed = continue_analysis(self.directory, max_rounds=1)
        self.assertEqual(resumed['id'], first['id'])
        self.assertEqual(resumed['status'], 'observed', resumed)
        self.assertEqual(read_json(self.directory / 'harness.json'), config)
        self.assertGreater(len(list((self.directory / 'runs').iterdir())), before)
        current = support.PROBE_SOURCE.read_bytes()
        self.assertEqual((harness / 'src/main/java/lightre/support/ProbeJni.java').read_bytes(), current)
        new_run = Path(read_json(resumed['latest_verification'])['runs'][0]['run'])
        self.assertEqual((new_run / 'harness/src/main/java/lightre/support/ProbeJni.java').read_bytes(), current)
        self.assertEqual(old_helper.read_text(), OLD_PROBE)
        self.assertEqual((old_run / 'manifest.json').read_bytes(), old_manifest)
        replay = execute_case(self.directory, replay=old_run)
        self.assertEqual(replay['status'], 'observed', replay)
        replay_helper = Path(replay['run']) / 'harness/src/main/java/lightre/support/ProbeJni.java'
        self.assertEqual(replay_helper.read_text(), OLD_PROBE)
        self.assertEqual(old_helper.read_text(), OLD_PROBE)

    def test_busy_writer_prevents_upgrade_and_customized_helper_survives_explicit_retry(self):
        first, _, harness = self.old_task()
        helper = harness / 'src/main/java/lightre/support/ProbeJni.java'
        manifest = (harness / '.lightre-support.json').read_bytes()
        with exclusive(self.directory, harness):
            with self.assertRaises(WriterBusy):
                continue_analysis(self.directory, max_rounds=1)
            self.assertEqual(helper.read_text(), OLD_PROBE)
            self.assertEqual((harness / '.lightre-support.json').read_bytes(), manifest)
        customized = OLD_PROBE + '// target-specific implementation\n'
        helper.write_text(customized, encoding='utf-8')
        with patch('rehost.workflow.run_blocking', side_effect=AssertionError('current target already runs')):
            resumed = continue_analysis(self.directory, retry=True, max_rounds=1)
        self.assertEqual(resumed['id'], first['id'])
        self.assertEqual(resumed['status'], 'observed', resumed)
        self.assertEqual(helper.read_text(), customized)

    def test_legacy_project_without_manifest_updates_its_existing_copy_in_place(self):
        first, _, harness = self.old_task()
        original = harness / 'src/main/java/lightre/support/ProbeJni.java'
        legacy = harness / 'src/main/java/generated/lightre/support/ProbeJni.java'
        legacy.parent.mkdir(parents=True)
        original.rename(legacy)
        (harness / '.lightre-support.json').unlink()
        with patch.object(support, 'LEGACY_PROBE_SHA256', frozenset({sha(OLD_PROBE)})), \
             patch('rehost.workflow.run_blocking', side_effect=AssertionError('must recheck the existing task')):
            resumed = continue_analysis(self.directory, max_rounds=1)
        self.assertEqual(resumed['id'], first['id'])
        self.assertEqual(resumed['status'], 'observed', resumed)
        self.assertFalse(original.exists(), 'upgrading an existing copy must not add a duplicate Java class')
        self.assertEqual(legacy.read_bytes(), support.PROBE_SOURCE.read_bytes())
        self.assertEqual((harness / '.lightre-support-backups' /
                          (sha(OLD_PROBE) + '.java')).read_text(), OLD_PROBE)

    def test_relocated_installation_resumes_same_task_without_rewriting_its_fixed_inputs(self):
        first, config, harness = self.old_task()
        task = Path(first['directory'])
        inputs_before = {path: Path(path).read_bytes()
                         for path in read_json(task / 'protected.json')['inputs']}
        relocated = self.fixture.root / 'other-install/rehost/workflows/unidbg/WORKFLOW.md'
        relocated.parent.mkdir(parents=True)
        from rehost.workflow import WORKFLOW
        relocated.write_bytes(WORKFLOW.read_bytes())
        with patch('rehost.workflow.WORKFLOW', relocated), \
             patch('rehost.workflow.run_blocking', side_effect=AssertionError('must resume and recheck')):
            resumed = continue_analysis(self.directory, max_rounds=1)
        self.assertEqual(resumed['id'], first['id'])
        self.assertEqual(resumed['status'], 'observed', resumed)
        self.assertEqual(read_json(self.directory / 'harness.json'), config)
        self.assertEqual({path: Path(path).read_bytes() for path in inputs_before}, inputs_before)
        self.assertEqual((harness / 'src/main/java/lightre/support/ProbeJni.java').read_bytes(),
                         support.PROBE_SOURCE.read_bytes())

    def test_cancelled_task_is_not_automatically_restarted_for_support_updates(self):
        first, _, harness = self.old_task()
        state_path = Path(first['directory']) / 'state.json'
        state = read_json(state_path)
        state['status'] = 'cancelled'
        write_json(state_path, state)
        before = len(list((self.directory / 'runs').iterdir()))
        resumed = continue_analysis(self.directory, max_rounds=1)
        self.assertEqual(resumed['status'], 'cancelled')
        self.assertEqual(len(list((self.directory / 'runs').iterdir())), before)
        self.assertEqual((harness / 'src/main/java/lightre/support/ProbeJni.java').read_text(), OLD_PROBE)

    def test_removed_previous_installation_is_not_needed_to_resume_and_upgrade(self):
        from rehost.workflow import WORKFLOW, WORKFLOWS
        previous_install = self.fixture.root / 'removed-install'
        previous_workflow = previous_install / 'rehost/workflows/unidbg/WORKFLOW.md'
        shutil.copytree(WORKFLOWS, previous_workflow.parent)
        with patch('rehost.workflow.WORKFLOW', previous_workflow):
            first, _, harness = self.old_task()
        task = Path(first['directory'])
        protected = read_json(task / 'protected.json')
        self.assertTrue(any(Path(path).is_relative_to(previous_install)
                            for path in protected['executor']))
        inputs_before = {path: Path(path).read_bytes() for path in protected['inputs']}
        association_before = (self.directory / 'harness.json').read_bytes()
        shutil.rmtree(previous_install)
        self.assertFalse(previous_workflow.exists())
        with patch('rehost.workflow.run_blocking', side_effect=AssertionError('must verify the saved task')):
            resumed = continue_analysis(self.directory, max_rounds=1)
        self.assertEqual(resumed['id'], first['id'])
        self.assertEqual(resumed['status'], 'observed', resumed)
        self.assertEqual((self.directory / 'harness.json').read_bytes(), association_before)
        self.assertEqual({path: Path(path).read_bytes() for path in inputs_before}, inputs_before)
        self.assertEqual((harness / 'src/main/java/lightre/support/ProbeJni.java').read_bytes(),
                         support.PROBE_SOURCE.read_bytes())
        current = read_json(task / 'protected.json')['executor']
        self.assertTrue(current)
        self.assertTrue(all(Path(path).is_file() for path in current))
        self.assertFalse(any(Path(path).is_relative_to(previous_install) for path in current))
        self.assertIn(str(WORKFLOW), current)

