"""Exercise the real edit endpoints without touching the configured library."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch

import app
from core.edit_queue import EditQueue


class EditTests(TestCase):
    def setUp(self):
        library = self.enterContext(TemporaryDirectory())
        for module in ('app', 'core.batch.processor', 'core.file_utils'):
            self.enterContext(patch(module + '.MUSIC_DIR', library))
        self.enterContext(patch.object(app, 'edits', EditQueue(capacity=2)))
        self.enterContext(patch.object(app, 'history'))
        self.client = app.app.test_client()
        for name in ('a.wav', 'b.wav', 'c.wav'):
            (Path(library) / name).touch()
        self.enterContext(patch.object(app.mutagen_handler, 'read_existing_metadata', return_value={'title': 'old'}))
        self.enterContext(patch.object(app.mutagen_handler, 'discover_all_metadata', return_value={}))

    def submit(self, value):
        return self.client.post('/apply-field-to-folder', headers={'Prefer': 'respond-async'},
                                json={'field': 'title', 'value': value})

    def finish(self, job_id):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            snapshot = self.client.get('/jobs', query_string={'id': job_id}).json
            if job_id in snapshot['finished']:
                return snapshot['finished'][job_id]
            sleep(.01)
        self.fail('Job did not finish')

    def test_fifo_progress_navigation_and_partial_failure(self):
        started, release = Event(), Event()
        calls = []

        def write(path, tags):
            calls.append(tags['title'])
            if len(calls) == 2:
                started.set()
                release.wait(3)
                raise PermissionError('write failed')

        with patch.object(app, 'apply_metadata_to_file', write):
            try:
                first = self.submit('first')
                self.assertEqual(first.status_code, 202)
                self.assertTrue(started.wait(2))
                second = self.submit('second')
                self.assertEqual(second.status_code, 202)
                self.assertEqual(self.submit('overflow').status_code, 429)
                self.assertEqual(len(self.client.get('/files/').json['files']), 3)
                active = self.client.get('/jobs').json['active']
                self.assertEqual([job['id'] for job in active], [first.json['jobId'], second.json['jobId']])
                self.assertEqual((active[0]['done'], active[0]['total']), (1, 3))
                self.assertEqual(calls, ['first', 'first'])
            finally:
                release.set()
            result = self.finish(first.json['jobId'])['result']
            self.assertEqual((result['status'], result['filesUpdated']), ('partial', 2))
            self.assertEqual(self.finish(second.json['jobId'])['result']['status'], 'success')
            self.assertEqual(calls, ['first'] * 3 + ['second'] * 3)
            self.assertEqual(app.history.add_action.call_count, 2)

    def test_error_and_synchronous_compatibility(self):
        queued = self.client.post('/apply-field-to-folder', json={}, headers={'Prefer': 'respond-async'})
        self.assertEqual(self.finish(queued.json['jobId'])['code'], 400)
        missing = self.client.post('/metadata/missing.wav', json={'title': 'test'})
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json['error'], 'File not found')

    def test_skips_and_errors(self):
        with patch.object(app.mutagen_handler, 'get_all_fields', return_value={}), \
             patch.object(app.mutagen_handler, 'read_metadata', return_value={}), \
             patch.object(app.mutagen_handler, 'delete_field', side_effect=[False, True, PermissionError()]):
            response = self.client.post('/delete-field-from-folder', json={'fieldId': 'title'},
                                        headers={'Prefer': 'respond-async'})
            result = self.finish(response.json['jobId'])['result']
            self.assertEqual((result['filesSkipped'], result['filesUpdated'], len(result['errors'])), (1, 1, 1))
