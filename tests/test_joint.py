"""Offline mailbox and file publication checks. No PLC or movement fixtures."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from rail_studio.joint import LOG_FILES, PROTOCOL, JointError, archive_logs, find_ready


class JointFiles(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, THZ_JOINT_DIR=str(self.root / 'mail')))
        self.box = self.root / 'mail' / str(uuid4())
        self.out = self.root / 'uxr_example'
        self.out.mkdir()
        self.record = dict(session_id=self.box.name, capture_strategy='continuous_segmented_speed_v1',
                           protocol_test=False, output_dir=str(self.out))
        (self.out / 'session.json').write_text(json.dumps(self.record), encoding='utf8')
        self.offer = dict(session_id=self.box.name, protocol=PROTOCOL, request_id='', state='ready',
                          interval_s=.1, max_segments=60, duration_s=5.9, shot_count=60,
                          cancel_file=str(self.root / 'cancel.request'),
                          transport='tcpclient', output_dir=str(self.out), updated_ms=int(time.time()*1000))
        self.box.mkdir(parents=True)
        self.publish()

    def publish(self, **changes):
        (self.box / 'scope.json').write_text(json.dumps(dict(self.offer, **changes)), encoding='utf8')

    def test_discovery_requires_one_fresh_unclaimed_identity(self):
        self.assertEqual(find_ready().box, self.box)
        for changes in [dict(updated_ms=0), dict(transport='offline-mock'), dict(state='acquiring'),
                        dict(session_id=str(uuid4())), dict(max_segments=5)]:
            self.publish(**changes)
            with self.assertRaises(JointError):
                find_ready()
        self.publish()
        other = self.box.parent / str(uuid4())
        other.mkdir()
        (other / 'scope.json').write_text(json.dumps(dict(self.offer, session_id=other.name)), encoding='utf8')
        with self.assertRaisesRegex(JointError, '多个'):
            find_ready()
        (other / 'start.json').touch()
        self.assertEqual(find_ready().box, self.box)
        (self.box / 'start.json').touch()
        with self.assertRaises(JointError):
            find_ready()

    def test_cancel_expiry_and_claim_do_not_publish(self):
        joint = find_ready()
        stop = Event()
        with self.assertRaises(JointError):
            joint.prepare(stop, None, time.monotonic()-130)
        stop.set()
        with self.assertRaises(JointError):
            joint.prepare(stop, None, time.monotonic())
        cmd = self.box / 'start.json'
        self.assertFalse(cmd.exists())
        stop.clear()
        cancel=Path(self.offer['cancel_file'])
        cancel.touch()
        with self.assertRaises(JointError):
            joint.prepare(stop, None, time.monotonic())
        cancel.unlink()
        cmd.write_text('reserved')
        with self.assertRaises(JointError):
            joint.prepare(stop, None, time.monotonic())
        self.assertEqual(cmd.read_text(), 'reserved')

    def test_one_second_gate_and_terminal_state(self):
        joint = find_ready()
        ack = dict(self.offer, state='acquiring', request_id=joint.request_id, segments=11)
        self.assertTrue(joint._active(ack))
        self.assertFalse(joint._active(dict(ack, segments=10)))
        for changes in [dict(state='complete'), dict(request_id='old'), dict(updated_ms=0),
                        dict(segments=0), dict(segments=60), dict(interval_s=.2)]:
            with self.assertRaises(JointError):
                joint._active(dict(ack, **changes))

    def test_scope_replacement_during_start_check(self):
        joint = find_ready()
        joint.deadline = time.monotonic() + 10
        stop = Event()
        (self.box / 'scope.json').unlink()
        with self.assertRaisesRegex(JointError, 'scope.json'):
            joint.before_start(stop)
        self.assertIsNone(joint.accepted)

        self.publish(state='acquiring', request_id=joint.request_id, segments=11)
        status = (self.box / 'scope.json').read_text(encoding='utf8')
        with patch.object(Path, 'read_text', side_effect=[FileNotFoundError(), PermissionError(), status]):
            joint.before_start(stop)
        self.assertEqual(joint.accepted['segments'], 11)

    def test_archive_preserves_names_hashes_and_existing_target(self):
        check = self.root / 'check_example'
        control = self.root / 'control_example'
        for folder in (check,control):
            folder.mkdir()
            for name in LOG_FILES:
                (folder / name).write_bytes(name.encode())
        backup = 'before_example.json'
        (self.root / backup).write_text('{}')
        (control / 'extra').touch()
        with self.assertRaises(FileNotFoundError):
            archive_logs(self.out,check,control,'before_missing.json',{})
        self.assertFalse((self.out / 'rail_logs').exists())
        joint = find_ready()
        self.publish(state='discarded', request_id=joint.request_id)
        with self.assertRaisesRegex(JointError, '已弃用'):
            joint.archive(check,control,dict(backup=backup))
        self.assertFalse((self.out / 'rail_logs').exists())
        final = self.root / 'uxr_final'
        final.mkdir()
        self.publish(state='timing',request_id=joint.request_id,output_dir=str(final))
        meta = dict(self.record,output_dir=str(final))
        file = final / 'session.json'
        file.write_text(json.dumps(dict(meta, session_id='wrong')))
        with self.assertRaises(JointError):
            joint.archive(check,control,dict(backup=backup))
        file.write_text(json.dumps(meta))
        dest = joint.archive(check,control,dict(backup=backup))
        self.assertEqual(dest,final / 'rail_logs')
        self.assertFalse((dest / control.name / 'extra').exists())
        info = json.loads((dest / 'experiment.json').read_text())
        self.assertEqual(len(info['sha256']),11)
        for name in info['sha256']:
            self.assertEqual((self.root / name).read_bytes(), (dest / name).read_bytes())
        with self.assertRaises(JointError):
            joint.archive(check,control,dict(backup=backup))
