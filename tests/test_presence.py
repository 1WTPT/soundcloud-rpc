import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from presence import PresenceController, Track, track_from_snapshot


class FakeRPC:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def connect(self):
        if self.fail:
            raise ConnectionError('Discord closed')
        self.calls.append('connect')

    def clear(self):
        self.calls.append('clear')

    def update(self, **fields):
        self.calls.append(fields)

    def close(self):
        self.calls.append('close')


class Tests(unittest.TestCase):
    def test_paused_missing_and_malformed(self):
        for data in (None, [], {}, {'playing': False, 'title': 'Song'},
                     {'playing': True, 'title': 7}):
            self.assertIsNone(track_from_snapshot(data))

    def test_urls_and_unicode_limits(self):
        track = track_from_snapshot({'playing': True, 'title': 'Я' * 150,
            'artist': 'Artist', 'url': 'https://soundcloud.com.evil.test/a/b',
            'artwork': 'file:///C:/private.jpg'})
        self.assertLessEqual(len(track.title.encode()), 120)
        self.assertEqual(track.url, '')
        self.assertEqual(track.artwork, '')
        self.assertNotIn('buttons', track.fields())

    def test_public_cover_and_button(self):
        track = track_from_snapshot({'playing': True, 'title': 'A',
            'artwork': 'https://i1.sndcdn.com/art.jpg',
            'url': 'https://soundcloud.com/artist/track'})
        self.assertEqual(track.fields()['large_image'], 'https://i1.sndcdn.com/art.jpg')
        self.assertEqual(track.fields()['details'], 'A ')
        self.assertIn('buttons', track.fields())

    def test_listening_payload_has_visible_header_and_preserves_profile(self):
        from pypresence.payloads import Payload
        from pypresence.types import ActivityType
        rpc = FakeRPC()
        controller = PresenceController(lambda: rpc, activity_type=ActivityType.LISTENING)
        controller.tick(Track('Порш', 'OG Buda', artwork='https://i1.sndcdn.com/art.jpg',
                              url='https://soundcloud.com/artist/track',
                              position=174, duration=176, sampled_at=1174))
        activity = Payload.set_activity(**rpc.calls[-1]).data['args']['activity']
        self.assertEqual(activity['type'], 2)
        self.assertEqual(activity['name'], 'SoundCloud')
        self.assertEqual(activity['details'], 'Порш')
        self.assertEqual(activity['state'], 'OG Buda')
        self.assertEqual(activity['timestamps'], {'start': 1000, 'end': 1176})
        self.assertEqual(activity['assets']['large_image'], 'https://i1.sndcdn.com/art.jpg')
        self.assertNotIn('large_text', activity['assets'])
        self.assertEqual(activity['buttons'], [{'label': 'Open on SoundCloud',
                                                'url': 'https://soundcloud.com/artist/track'}])
        for value in ('Порш', 'OG Buda'):
            self.assertEqual(str(activity).count(value), 1)

    def test_track_change_pause_resume_and_close(self):
        rpc = FakeRPC()
        clock = [0]
        controller = PresenceController(lambda: rpc, lambda: clock[0])
        first = Track('First', 'Artist')
        controller.tick(first)
        controller.tick(first)
        self.assertEqual(sum(isinstance(c, dict) for c in rpc.calls), 1)
        clock[0] = 6
        controller.tick(Track('Second', 'Artist'))
        clock[0] = 12
        controller.tick(None)
        self.assertEqual(rpc.calls[-1], 'clear')
        clock[0] = 18
        controller.tick(first)
        self.assertEqual(rpc.calls[-1]['details'], 'First')
        controller.close()
        self.assertEqual(rpc.calls[-2:], ['clear', 'close'])

    def test_retry_and_restore_after_discord_restart(self):
        bad, good = FakeRPC(fail=True), FakeRPC()
        clients = iter((bad, good))
        clock = [0]
        controller = PresenceController(lambda: next(clients), lambda: clock[0])
        track = Track('Song', 'Artist')
        controller.tick(track)
        self.assertIsNone(controller.rpc)
        clock[0] = 4
        controller.tick(track)
        self.assertEqual(good.calls, [])
        clock[0] = 10
        controller.tick(track)
        self.assertEqual(good.calls[-1]['details'], 'Song')

    def test_latest_track_wins_during_throttle(self):
        rpc = FakeRPC()
        clock = [0]
        controller = PresenceController(lambda: rpc, lambda: clock[0])
        controller.tick(Track('First', 'Artist'))
        clock[0] = 2
        controller.tick(Track('Skipped', 'Artist'))
        clock[0] = 6
        controller.tick(Track('Current', 'Artist'))
        self.assertEqual(rpc.calls[-1]['details'], 'Current')
        self.assertFalse(any(isinstance(c, dict) and c['details'] == 'Skipped' for c in rpc.calls))

    def test_heartbeat_detects_disconnect_without_track_change(self):
        rpc = FakeRPC()
        clock = [0]
        controller = PresenceController(lambda: rpc, lambda: clock[0])
        track = Track('Song', 'Artist')
        controller.tick(track)
        def disconnected(**_):
            raise ConnectionError('Discord restarted')
        rpc.update = disconnected
        clock[0] = 30
        controller.tick(track)
        self.assertIsNone(controller.rpc)

    def test_timestamps_match_current_position(self):
        track = Track('Song', 'Artist', position=16, duration=126, sampled_at=1000)
        self.assertEqual(track.fields()['start'], 984)
        self.assertEqual(track.fields()['end'], 1110)

    def test_invalid_or_unknown_duration_omits_progress(self):
        for pos, duration in ((16, 0), (16, None), (200, 126), (True, 126),
                              (float('nan'), 126), (16, float('inf'))):
            track = track_from_snapshot({'playing':True, 'title':'Song',
                'position':pos, 'duration':duration})
            self.assertNotIn('start', track.fields())
            self.assertNotIn('end', track.fields())

    def test_time_passes_without_spam_but_seek_updates_timestamps(self):
        rpc = FakeRPC()
        clock = [0]
        controller = PresenceController(lambda: rpc, lambda: clock[0], activity_type=2)
        controller.tick(Track('Song','Artist',position=16,duration=126,sampled_at=1000))
        clock[0] = 6
        controller.tick(Track('Song','Artist',position=22,duration=126,sampled_at=1006))
        self.assertEqual(sum(isinstance(c,dict) for c in rpc.calls),1)
        clock[0] = 8
        controller.tick(Track('Song','Artist',position=90,duration=126,sampled_at=1008))
        self.assertEqual(rpc.calls[-1]['start'],918)
        self.assertEqual(rpc.calls[-1]['end'],1044)
        self.assertEqual(rpc.calls[-1]['activity_type'],2)

    def test_resume_reanchors_progress(self):
        rpc = FakeRPC()
        clock = [0]
        controller = PresenceController(lambda: rpc, lambda: clock[0])
        controller.tick(Track('Song','Artist',position=16,duration=126,sampled_at=1000))
        clock[0] = 6
        controller.tick(None)
        clock[0] = 20
        controller.tick(Track('Song','Artist',position=22,duration=126,sampled_at=1020))
        self.assertEqual(rpc.calls[-1]['start'],998)
        self.assertEqual(rpc.calls[-1]['end'],1124)

    def test_hover_header_independent_of_artist_and_track_name(self):
        fields = Track('Винра (feat. 163ONMYNECK)', 'OG Buda').fields()
        self.assertEqual(fields['name'], 'SoundCloud')
        self.assertEqual(fields['details'], 'Винра (feat. 163ONMYNECK)')
        self.assertEqual(fields['state'], 'OG Buda')
        self.assertNotIn('SoundCloudRPC', str(fields))

    def test_missing_artist_does_not_repeat_hover_header(self):
        from pypresence.payloads import Payload
        fields = Track('X', '').fields()
        activity = Payload.set_activity(activity_type=2, **fields).data['args']['activity']
        self.assertEqual(activity['name'], 'SoundCloud')
        self.assertEqual(activity['details'], 'X ')
        self.assertNotIn('state', activity)

    def test_discord_ipc_frame_for_hover_and_clear(self):
        import asyncio
        import json
        import struct
        from unittest.mock import Mock
        from pypresence import Presence
        from pypresence.types import ActivityType

        class LocalPresence(Presence):
            # Use the real library's update, send_data and clear. Nothing
            # connects to the desktop client or broadcasts a user's status.
            def __init__(self):
                self.loop = asyncio.new_event_loop()
                self.sock_writer = Mock()
                self.client_id = '0'

            def connect(self):
                pass

            async def read_output(self):
                return {}

        rpc = LocalPresence()
        self.addCleanup(rpc.loop.close)
        controller = PresenceController(lambda: rpc, activity_type=ActivityType.LISTENING)
        controller.tick(Track('OG Buda - Икс', 'Русская Рэп-Сцена'))
        controller.close()
        frames = []
        for call in rpc.sock_writer.write.call_args_list:
            frame = call.args[0]
            op, length = struct.unpack('<II', frame[:8])
            self.assertEqual(length, len(frame) - 8)
            if op == 1:
                cmd = json.loads(frame[8:])
                self.assertEqual(cmd['cmd'], 'SET_ACTIVITY')
                frames.append(cmd['args'].get('activity'))
        self.assertEqual(len(frames), 3)
        self.assertIsNone(frames[0])
        self.assertIsNone(frames[2])
        self.assertEqual(frames[1]['type'], 2)
        self.assertEqual([frames[1][field] for field in ('name', 'details', 'state')],
                         ['SoundCloud', 'OG Buda - Икс', 'Русская Рэп-Сцена'])


if __name__ == '__main__':
    unittest.main()
