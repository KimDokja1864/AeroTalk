import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import client


class DemoTests(unittest.TestCase):
    def test_participants(self):
        rows=client.demo_messages()
        self.assertEqual({'Вы','ChatGPT'},{r['name'] for r in rows})
        self.assertTrue(all(r['out']==(r['name']=='Вы') for r in rows))

    def test_topics(self):
        transcript=' '.join(r['text'] for r in client.demo_messages())
        for s in ['AeroTalk','Workspace Workers','Sleepyhead']:
            self.assertIn(s,transcript)

    def test_clean_start(self):
        rows=client.demo_messages()
        rows.append(dict(text='unsaved'))
        self.assertNotEqual(rows,client.demo_messages())

    def test_asset(self):
        self.assertEqual((client.ROOT/'sleep.png').read_bytes()[:8],b'\x89PNG\r\n\x1a\n')

    def test_profile_upgrade(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            base=Path(d)
            old=base/'TeleSkype'/'login.bin'
            new=base/'AeroTalk'/'login.bin'
            self.assertEqual(client.profile_path(base),new)
            old.parent.mkdir()
            old.touch()
            self.assertEqual(client.profile_path(base),old)
            new.parent.mkdir()
            new.touch()
            self.assertEqual(client.profile_path(base),new)
