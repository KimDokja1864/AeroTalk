import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, AsyncMock, patch
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import client
from test_client import Fake

class Network(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app=client.Client()
        self.app.state='ready'
        self.app.tg=Fake()
        self.app.peers['1']=self.app.tg.peer

    async def test_reply(self):
        await self.app.dispatch(dict(action='send',peer='1',reply=7,text='ok'))
        self.assertEqual(self.app.tg.sent[0][-1]['reply_to'],7)

    async def test_denied_read(self):
        self.app.tg.send_read_acknowledge=AsyncMock(return_value=False)
        with self.assertRaises(client.Problem):
            await self.app.dispatch(dict(action='read',peer='1',msg=7))

    async def test_private(self):
        with self.assertRaises(client.Problem):
            await self.app.dispatch(dict(action='ads',peer='1'))

    async def test_requests(self):
        self.app.peers['1'].bot=True
        ad=NS(random_id=b'123',title='Title',message='Text',url='https://example.org',button_text='Open',can_report=True)
        self.app.tg=AsyncMock(return_value=NS(messages=[ad]))
        api=Mock()
        with patch.dict(sys.modules,{'telethon.tl.functions':NS(messages=api)}):
            result=await self.app.dispatch(dict(action='ads',peer='1'))
            self.assertEqual(result[0]['token'],ad.random_id)
            api.ViewSponsoredMessageRequest.assert_not_called()
            for action in ('ad_view','ad_click','ad_report'):
                await self.app.dispatch(dict(action=action,peer='1',token=b'123',option=b'1'))
            api.ViewSponsoredMessageRequest.assert_called_once_with(random_id=b'123')
            api.ClickSponsoredMessageRequest.assert_called_once_with(random_id=b'123',media=False)
            api.ReportSponsoredMessageRequest.assert_called_once_with(random_id=b'123',option=b'1')

class Window(unittest.TestCase):
    def setUp(self):
        a=self.a=client.Desktop.__new__(client.Desktop)
        a.demo=a.closing=False
        a.current='1'
        a.lookup={'1':dict(unread=2,readonly=True)}
        a.rows=[dict(id=11)]
        a.ads=[]
        a.fetching=set()
        a.ad_cache={}
        a.reading=set()
        a.seen=set()
        a.active=Mock(return_value=True)
        a.body=Mock(offset=80)
        a.body.winfo_height.return_value=120
        a.last_post=80
        a.call=Mock()
        a.draw_list=Mock()
        a.status=Mock()
        a.root=Mock()
        a.position_history=Mock()
        a.banner_height=0

    def test_seen(self):
        a=self.a
        ad=dict(token=b'1')
        a.ads=[ad]
        a.blocks=[(155,88,ad,['test'])]
        a.view_ad(ad)
        a.call.assert_not_called()
        a.body.offset=90
        a.active.return_value=False
        a.view_ad(ad)
        a.call.assert_not_called()
        a.active.return_value=True
        a.view_ad(ad)
        a.view_ad(ad)
        self.assertEqual(a.call.call_count,1)
        self.assertEqual(a.call.call_args.args[0],'ad_view')

    def test_cache(self):
        a=self.a
        with patch.object(client.time,'monotonic',return_value=0) as clock:
            a.fetch_ads()
            a.call.call_args.args[1]([])
            clock.return_value=299
            a.fetch_ads()
            self.assertEqual(a.call.call_count,1)
            clock.return_value=301
            a.fetch_ads()
            self.assertEqual(a.call.call_count,2)

    def test_read(self):
        a=self.a
        a.mark_read()
        a.mark_read()
        self.assertEqual(a.call.call_count,1)
        a.call.call_args.args[2]('failure')
        self.assertEqual(a.lookup['1']['unread'],2)
        a.mark_read()
        a.call.call_args.args[1]({})
        self.assertEqual(a.lookup['1']['unread'],0)

    def test_failed_reply(self):
        a=self.a
        a.writable=lambda:True
        a.replies={'1':dict(id=4)}
        a.controls=Mock()
        a.entry=Mock()
        a.entry.get.return_value='draft'
        a.submit()
        a.call.call_args.args[2]('offline')
        a.entry.delete.assert_not_called()
        self.assertEqual(a.replies['1']['id'],4)
        self.assertFalse(a.sending)

    def test_links(self):
        for url in ['file:///C:/test','javascript:void(0)','https://a@b','https://bad host','http://[']:
            self.assertFalse(client.ad_link(url))
        self.assertTrue(client.ad_link('https://t.me/SecretAdTestChannel'))

class InstalledLibrary(unittest.TestCase):
    def test_wire_requests(self):
        try:
            import telethon
        except ModuleNotFoundError:
            self.skipTest('Needs Telethon installed by Start.cmd')
        from telethon.tl.functions import messages
        from telethon.tl.types import InputPeerSelf
        for request in [
            messages.GetSponsoredMessagesRequest(peer=InputPeerSelf()),
            messages.ViewSponsoredMessageRequest(random_id=b'123'),
            messages.ClickSponsoredMessageRequest(random_id=b'123',media=False),
            messages.ReportSponsoredMessageRequest(random_id=b'123',option=b'')
        ]:
            self.assertTrue(bytes(request))
