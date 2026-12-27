"""Media tests use a fake transport. No network or Telegram session."""
from pathlib import Path
import base64
import datetime
import io
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import client as c


def photo(i=9):
    return NS(id=i,out=False,date=datetime.datetime.now().astimezone(),file=NS(name=None,size=len(c.DUSK),
              mime_type='image/jpeg'),photo=NS(sizes=[]),raw_text='Подпись',sender=None,media=NS(),sender_id=11)


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app=c.Client()
        self.app.state='ready'
        self.app.peers['-123']=self.peer=NS(id=-123)
        self.m=photo()
        self.app.tg=NS(get_messages=AsyncMock(return_value=self.m),
                       download_media=AsyncMock(return_value=c.DUSK),send_file=AsyncMock(return_value=self.m))

    async def test_thumb(self):
        cls=type('PhotoSize',(),{})
        sizes=[]
        for w in [100,320,1200]:
            obj=cls()
            obj.w=w
            obj.h=w//2
            sizes.append(obj)
        self.m.photo.sizes=sizes
        result=await self.app.dispatch(dict(action='preview',peer='-123',msg=9))
        self.assertEqual(result['content'],c.DUSK)
        self.app.tg.download_media.assert_awaited_once_with(self.m,file=bytes,thumb=sizes[1])

    async def test_full_size(self):
        result=await self.app.dispatch(dict(action='download',peer='-123',msg=9))
        self.app.tg.get_messages.assert_awaited_once_with(self.peer,ids=9)
        self.app.tg.download_media.assert_awaited_once_with(self.m,file=bytes)
        self.assertEqual(result['content'],c.DUSK)
        self.assertEqual(c.safe_picture_name(result['content'],result['name']),'Фото.png')

    async def test_protected(self):
        for mode in ('download','preview'):
            for key in ('noforwards','ttl_period','protected_chat','timer'):
                self.m.noforwards=key=='noforwards'
                self.m.ttl_period=1 if key=='ttl_period' else None
                self.peer.noforwards=key=='protected_chat'
                self.m.media.ttl_seconds=1 if key=='timer' else None
                self.assertFalse(c.message(self.m,protected=self.peer.noforwards)['image'])
                with self.assertRaises(c.Problem):
                    await self.app.dispatch(dict(action=mode,peer='-123',msg=9))
        self.app.tg.download_media.assert_not_awaited()

    async def test_oversized(self):
        self.m.file.size=c.LIMIT+1
        self.assertFalse(c.message(self.m)['download'])
        with self.assertRaises(c.Problem):
            await self.app.dispatch(dict(action='download',peer='-123',msg=9))
        self.app.tg.download_media.assert_not_awaited()

    async def test_photo_or_file(self):
        for is_photo in (True,False):
            await self.app.dispatch(dict(action='send',peer='-123',file=dict(name='a.png',as_photo=is_photo,
                                    data=base64.b64encode(c.DUSK).decode())))
            args,opts=self.app.tg.send_file.await_args
            self.assertEqual(opts,{'force_document':not is_photo})
            self.assertEqual(args[1].getvalue(),c.DUSK)

    async def test_images_and_documents(self):
        m=self.m
        self.assertTrue(c.message(m)['image'])
        self.assertEqual(c.message(m)['text'],'Подпись')
        m.photo=None
        m.file.mime_type='application/octet-stream'
        m.file.name='File.JPEG'
        self.assertTrue(c.message(m)['image'])
        m.file.name='report.pdf'
        self.assertFalse(c.message(m)['image'])

    async def test_no_large_auto_request(self):
        self.m.file.size=1024000
        data=await self.app.dispatch(dict(action='preview',peer='-123',msg=9))
        self.assertIsNone(data['content'])
        self.app.tg.download_media.assert_not_awaited()


class LocalPhotos(unittest.TestCase):
    def test_scaling(self):
        self.assertEqual(c.fit_size((1200,720),(204,124)),(204,122))
        self.assertEqual(c.fit_size((40,90),(204,124)),(40,90))
        with self.assertRaises(c.Problem):c.check_bounds(10000,5000)

    def test_demo_click(self):
        app=c.Desktop.__new__(c.Desktop)
        app.demo=True
        app.local={0:c.DUSK}
        app.converted={}
        app.show_image=Mock()
        app.call=Mock()
        app.open_photo(dict(id=0,file='Сумерки.png'))
        app.call.assert_not_called()
        app.show_image.assert_called_once_with(c.DUSK,'Сумерки.png',converted=None)

    def test_chat_switch_during_download(self):
        app=c.Desktop.__new__(c.Desktop)
        app.demo=False
        app.pending=set()
        app.current='first'
        app.status=Mock()
        app.show_image=Mock()
        app.call=Mock()
        app.open_photo(dict(id=11,file='Файл.jpg'))
        args,kw=app.call.call_args
        self.assertEqual(args[0],'download')
        self.assertEqual(kw,{'peer':'first','msg':11})
        app.current='second'
        args[1](dict(content=c.DUSK,name='test.png'))
        app.show_image.assert_not_called()

    @unittest.skipIf(c.Image is None,'Needs Pillow')
    def test_formats(self):
        for fmt in ('JPEG','WEBP','GIF','BMP','PNG'):
            buf=io.BytesIO()
            im=c.decode(c.DUSK).convert('RGB')
            im.save(buf,format=fmt)
            data=c.decode(buf.getvalue())
            self.assertEqual(data.size,(1200,720))
            self.assertEqual(c.decode(c.encoded(data,(200,120))).size,(200,120))
        with self.assertRaises(c.Problem):c.decode(b'corrupt')

    def test_all_png(self):
        for item in c.THEME.values():
            self.assertTrue(base64.b64decode(item).startswith(b'\x89PNG'))


if __name__=='__main__':unittest.main()
