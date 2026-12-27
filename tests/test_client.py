"""Offline tests using a Telegram substitute."""
import asyncio
import base64
import datetime
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import client

def msg(i, text='Привет', sender=None):
    return NS(id=i,raw_text=text,out=False,date=datetime.datetime.now().astimezone(),file=None,sender=sender)

class Fake:
    def __init__(self,*args,**kwargs):
        self.events=[]
        self.peer=NS(id=55,first_name='Test',contact=True,deleted=False)
        self.sent=[]
    def add_event_handler(self,fn,ev):
        self.events.append(fn)
    async def connect(self): pass
    async def disconnect(self): pass
    async def log_out(self): return True
    async def get_me(self): return NS(id=40,first_name='Me')
    async def qr_login(self):
        async def wait():
            raise NeedPassword()
        return NS(url='mock',wait=wait)
    async def sign_in(self,password):
        assert password=='fake'
    async def get_messages(self,peer,limit,offset_id):
        return [msg(i) for i in range(60,9,-1)]
    async def send_message(self,peer,text,**kwargs):
        self.sent.append((peer.id,text,kwargs))
        return msg(61,text)
    async def send_file(self,peer,stream,force_document):
        self.sent.append((peer.id,stream.name,stream.read()))
        return msg(62)
    async def get_dialogs(self,limit):
        m=msg(60)
        return [NS(id=55,entity=self.peer,message=m,date=m.date,is_channel=False,is_group=False,unread_count=2)]
    async def __call__(self,req):return NS(users=[self.peer])

class NeedPassword(Exception): pass
class Code:
    def __init__(self,**kw): pass
    def add_data(self,s): pass
    def make(self,**kw): pass
    def get_matrix(self):return [[True]]

fake_modules={'telethon':NS(TelegramClient=Fake,events=NS(NewMessage=object,MessageEdited=object,
              MessageDeleted=object,MessageRead=object),errors=NS(SessionPasswordNeededError=NeedPassword)),
              'telethon.sessions':NS(StringSession=lambda v:v),'qrcode':NS(QRCode=Code),
              'telethon.tl.functions.contacts':NS(GetContactsRequest=lambda **kw:None)}

class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.c=client.Client()
        self.c.tg=Fake()
        self.c.state='ready'
        self.c.peers={'55':self.c.tg.peer}

    async def test_login(self):
        c=client.Client()
        with patch.dict(sys.modules,fake_modules):
            await c.dispatch(dict(action='login',appId='12',hash='0'*32))
            await c.task
            self.assertEqual(c.state,'password')
            await c.dispatch(dict(action='password',password='fake'))
            self.assertEqual(c.state,'ready')
            data=await c.dispatch(dict(action='dialogs'))
            self.assertEqual(data['chats'][0]['name'],'Test')
            self.assertEqual(data['chats'][0]['id'],'55')
            await c.dispatch(dict(action='logout'))
            self.assertEqual(c.state,'idle')

    async def test_history(self):
        r=await self.c.dispatch(dict(action='history',peer='55'))
        self.assertTrue(r['more'])
        self.assertEqual([m['id'] for m in r['messages']],list(range(11,61)))

    async def test_send(self):
        await self.c.dispatch(dict(action='send',peer='55',text='**Привет**'))
        self.assertEqual(self.c.tg.sent,[(55,'**Привет**',dict(parse_mode=None,link_preview=False))])

    async def test_file(self):
        await self.c.dispatch(dict(action='send',peer='55',file=dict(name='x.jpg',data='YWJj')))
        self.assertEqual(self.c.tg.sent,[(55,'x.jpg',b'abc')])

    async def test_blocked(self):
        with self.assertRaises(client.Problem):
            await self.c.dispatch(dict(action='send',peer='999',text='test'))
        self.c.peers['55'].broadcast=True
        with self.assertRaises(client.Problem):
            await self.c.dispatch(dict(action='send',peer='55',text='test'))
        self.assertFalse(self.c.tg.sent)

    async def test_bad_text(self):
        for text in ['','   ','x'*4097,'🐟'*2049]:
            with self.assertRaises(client.Problem):
                await self.c.dispatch(dict(action='send',peer='55',text=text))

    async def test_protected(self):
        media=NS(file=NS(name='a',size=5),noforwards=True)
        self.assertFalse(client.attachment(media)[1])
        self.assertNotIn('/',client.filename('../../foo.txt'))

if __name__=='__main__':
    unittest.main()
