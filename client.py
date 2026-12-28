"""AeroTalk 0.4.0 | Desktop client."""
import os
import sys

# Windowed PyInstaller apps may have no console streams.
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w')

SMOKE = __name__ == '__main__' and '--smoke-test' in sys.argv
if SMOKE:
    import faulthandler
    import traceback
    log = open('aerotalk-smoke.log', 'w', encoding='utf-8', buffering=1)
    sys.stderr = sys.stdout = log
    faulthandler.dump_traceback_later(35, exit=True, file=log)
    print('Loading client')


import asyncio
import base64
import ctypes
import datetime as dt
import io
import json
import logging
import os
from pathlib import Path
import re
import sys
from contextlib import suppress
import threading
import time
import webbrowser
from urllib.parse import urlsplit

ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))


def profile_path(folder):
    current = folder / 'AeroTalk' / 'login.bin'
    previous = folder / 'TeleSkype' / 'login.bin'
    # Existing users keep the same DPAPI-protected session, with no duplicate.
    return previous if not current.exists() and previous.is_file() else current


PROFILE = profile_path(Path(os.environ.get('LOCALAPPDATA', str(Path.home()))))
LIMIT = 8 * 1024 * 1024


class Problem(Exception):
    pass


def protect(data, decrypt=False):
    """Use the Windows user's DPAPI store. No plaintext fallback."""
    if sys.platform != 'win32':
        raise Problem('Сохранение входа доступно только в Windows.')

    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]

    buf = ctypes.create_string_buffer(data)
    before = Blob(len(data), ctypes.cast(buf, ctypes.c_void_p))
    after = Blob()
    api = ctypes.windll.crypt32
    func = api.CryptUnprotectData if decrypt else api.CryptProtectData
    if not func(ctypes.byref(before), None, None, None, None, 1, ctypes.byref(after)):
        raise Problem('Windows не смогла обработать сохранённый вход.')
    try:
        return ctypes.string_at(after.data, after.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(after.data))


def describe(exc):
    if isinstance(exc, Problem):
        return str(exc)
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return 'Истекло время ожидания. Проверьте соединение и историю перед повторной отправкой.'
    name = type(exc).__name__
    if name == 'FloodWaitError':
        return 'Повторите через %s с.' % exc.seconds
    return {'ApiIdInvalidError': 'Проверьте API ID и API Hash.',
            'PasswordHashInvalidError': 'Неверный облачный пароль.',
            'ChatWriteForbiddenError': 'Нет разрешения на отправку в этот чат.',
            'AuthKeyUnregisteredError': 'Сеанс завершён. Откройте программу снова.',
            'ModuleNotFoundError': 'Нет зависимостей. Запустите Start.cmd.',
            'ConnectionError': 'Проверьте подключение к Telegram.'}.get(
                name, 'Ошибка соединения или операции (%s).' % name)


def filename(name):
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*\u202a-\u202e\u2066-\u2069]', '_', name or 'file.bin')
    return name[:160].strip('. ') or 'file.bin'


def display(person):
    return (getattr(person, 'title', '') or
            ' '.join(filter(None, [getattr(person, 'first_name', ''), getattr(person, 'last_name', '')]))
            or getattr(person, 'username', None) or 'Собеседник')


def status(person):
    if getattr(person, 'bot', False):
        return '', 'Бот'
    kind = type(getattr(person, 'status', None)).__name__
    if kind == 'UserStatusOnline':
        return 'online', 'В сети'
    if kind == 'UserStatusOffline':
        return 'offline', 'Не в сети'
    if kind == 'UserStatusRecently':
        return '', 'Был(а) недавно'
    return '', 'Личный чат'


IMAGE_EXTS = ('.jpg','.jpeg','.png','.webp','.bmp','.gif')
IMAGE_TYPES = ('image/jpeg','image/png','image/webp','image/bmp','image/gif')


def is_picture(m):
    f = getattr(m, 'file', None)
    if not f:
        return False
    return bool(getattr(m, 'photo', None) or getattr(f,'mime_type','') in IMAGE_TYPES
                or str(getattr(f,'name','')).lower().endswith(IMAGE_EXTS))


def attachment(m):
    if not m or not getattr(m, 'file', None):
        return '', False
    f = m.file
    label = filename(f.name or ('Фото.jpg' if m.photo else 'Вложение' + (f.ext or '.bin')))
    if getattr(m, 'noforwards', False) or getattr(m, 'ttl_period', None) or getattr(m.media, 'ttl_seconds', None):
        return 'Защищённое вложение', False
    if not f.size or f.size > LIMIT:
        return label + ' · недоступно в этой версии', False
    return label, True


def stamp(date):
    if not date:
        return '', ''
    local = date.astimezone()
    age = (dt.date.today() - local.date()).days
    day = {0: 'Сегодня', 1: 'Вчера'}.get(age, local.strftime('%d.%m.%Y'))
    return local.strftime('%H:%M'), day


def message(m, title='Собеседник', protected=False):
    hour, day = stamp(m.date)
    label, allowed = attachment(m)
    if label and protected:
        label, allowed='Защищённое вложение',False
    return dict(reply=getattr(m,"reply_to_msg_id",None),image=bool(allowed and is_picture(m)),sender=str(getattr(m,'sender_id','') or ''),id=m.id, out=bool(m.out), time=hour, day=day,
                name=display(m.sender) if m.sender else title,
                text=m.raw_text or ('' if label else '[Служебное сообщение или медиа]'),
                file=label, download=allowed)


class Client:
    def __init__(self):
        self.tg = self.task = None
        self.state = 'idle'
        self.rev = 0
        self.qr = self.reason = self.warning = None
        self.peers = {}
        self.contacts = None
        self.saved = False
        self.photos = {}
        self.senders = {}
        # All Telegram calls run on a single asyncio loop.

    async def close(self, revoke=False):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.tg:
            if revoke and self.state == 'ready':
                if not await self.tg.log_out():
                    raise Problem('Telegram не подтвердил выход. Проверьте раздел «Устройства».')
                if self.saved:
                    PROFILE.unlink(missing_ok=True)
            elif not self.saved and self.state == 'ready':
                with suppress(Exception):
                    await asyncio.wait_for(self.tg.log_out(), 6)
            await self.tg.disconnect()
        self.__init__()

    async def authorize(self, req):
        from telethon import TelegramClient, events, errors
        from telethon.sessions import StringSession
        import qrcode
        resume = req.get('resume', False)
        if resume:
            try:
                info = json.loads(protect(PROFILE.read_bytes(), True))
            except Exception:
                raise Problem('Вход недоступен. Забудьте сеанс на ПК и повторите авторизацию.')
        else:
            info = req
        app_id, app_hash = info.get('appId', ''), info.get('hash', '')
        if not (re.fullmatch('[0-9]{1,10}', app_id) and 0 < int(app_id) < 2**31
                and re.fullmatch('[a-fA-F0-9]{32}', app_hash)):
            raise Problem('Введите API ID и API Hash своего приложения.')
        self.settings = {'appId': app_id, 'hash': app_hash}
        self.keep = resume or bool(req.get('remember'))
        self.tg = TelegramClient(StringSession(info.get('session') if resume else None),
                                 int(app_id), app_hash, device_model='AeroTalk Desktop',
                                 app_version="0.4.0", lang_code='ru', flood_sleep_threshold=0,
                                 request_retries=1, connection_retries=2)
        async def changed(event):
            self.rev += 1
        for kind in (events.NewMessage, events.MessageEdited, events.MessageDeleted, events.MessageRead):
            self.tg.add_event_handler(changed, kind())
        await self.tg.connect()
        if resume:
            if not await self.tg.is_user_authorized():
                raise Problem('Старый сеанс недействителен. Войдите по QR-коду заново.')
            self.saved = True
            return await self.ready()
        for attempt in range(6):
            qr = await self.tg.qr_login()
            code = qrcode.QRCode(border=4)
            code.add_data(qr.url)
            code.make(fit=True)
            self.qr = code.get_matrix()
            self.state = 'qr'
            try:
                await qr.wait()
            except asyncio.TimeoutError:
                continue
            except errors.SessionPasswordNeededError:
                self.qr = None
                self.state = 'password'
                return
            return await self.ready()
        raise Problem('Время входа истекло. Запросите новый код.')

    async def run_login(self, req):
        try:
            await asyncio.wait_for(self.authorize(req), 235)
        except Exception as exc:
            self.state, self.reason, self.qr = 'error', describe(exc), None
            if self.tg:
                await self.tg.disconnect()

    async def ready(self):
        self.qr = None
        self.user = await self.tg.get_me()
        if not self.user:
            raise Problem('Не удалось получить профиль.')
        if self.keep:
            try:
                data = dict(self.settings, session=self.tg.session.save())
                blob = protect(json.dumps(data).encode())
                PROFILE.parent.mkdir(parents=True, exist_ok=True)
                tmp = PROFILE.with_suffix('.tmp')
                tmp.write_bytes(blob)
                tmp.replace(PROFILE)
                self.saved = True
            except Exception:
                self.warning = 'Не удалось сохранить вход. Проверьте «Устройства» после выхода.'
        self.state = 'ready'
        self.rev += 1

    def person(self, entity):
        online, detail = status(entity)
        return dict(id=str(entity.id), name=display(entity), status=online, detail=detail,
                    bot=bool(getattr(entity,'bot',False)),has_photo=bool(getattr(entity,'photo',None)), username=getattr(entity, 'username', '') or '', time='', unread=0,
                    preview=detail, contact=bool(getattr(entity, 'contact', False)))

    async def dialogs(self, force):
        from telethon.tl.functions.contacts import GetContactsRequest
        rev = self.rev
        rows = {}
        for d in await self.tg.get_dialogs(limit=100):
            key, entity = str(d.id), d.entity
            self.peers[key] = entity
            row = self.person(entity)
            if d.is_group:
                row.update(status='', detail='Групповой чат')
            elif d.is_channel:
                row.update(status='', detail='Канал', readonly=True)
            elif d.id == self.user.id:
                row.update(name='Избранное', detail='Личные заметки', status='')
            hour, day = stamp(d.date)
            preview = (d.message.raw_text or attachment(d.message)[0] or 'Медиа') if d.message else ''
            row.update(id=key, preview=preview[:110], time=hour if day == 'Сегодня' else day[:5],
                       unread=d.unread_count)
            rows[key] = row
        if self.contacts is None or force:
            try:
                self.contacts = (await self.tg(GetContactsRequest(hash=0))).users
            except Exception:
                self.contacts = []
        for u in self.contacts:
            key = str(u.id)
            if u.id == self.user.id or u.deleted:
                continue
            if key not in rows:
                self.peers[key] = u
                rows[key] = dict(self.person(u), onlyContact=True)
            rows[key]['contact'] = True
        self.peers[str(self.user.id)]=self.user
        me = self.person(self.user)
        me.update(status='online', detail='Подключено к Telegram')
        return dict(rev=rev, chats=list(rows.values()), me=me)

    async def dispatch(self, req):
        action = req.get('action')
        if action == 'ping':
            return dict(rev=self.rev, state=self.state, saved=PROFILE.is_file())
        if action == 'state':
            return dict(state=self.state, qr=self.qr, reason=self.reason, warning=self.warning)
        if action == 'login' and self.state in ('idle','error'):
            await self.close()
            self.state = 'connecting'
            self.task = asyncio.create_task(self.run_login(req))
            return {}
        if action == 'forget' and self.state != 'ready':
            PROFILE.unlink(missing_ok=True)
            return {}
        if action == 'password' and self.state == 'password':
            await self.tg.sign_in(password=req['password'])
            await self.ready()
            return {}
        if action == 'cancel' and self.state != 'ready':
            await self.close()
            return {}
        if self.state != 'ready':
            raise Problem('Сначала войдите в Telegram.')
        if action == 'logout':
            await self.close(revoke=True)
            return {}
        if action == 'dialogs':
            return await self.dialogs(req.get('force'))
        key = req.get('peer')
        peer = self.peers.get(key)
        if action=='photo' and peer is None:
            peer=self.senders.get(key)
        if peer is None:
            raise Problem('Чат недоступен. Обновите список.')
        if action in ('ads','ad_view','ad_click','ad_report'):
            if not (getattr(peer,'broadcast',False) or getattr(peer,'bot',False)):
                raise Problem('Здесь нет рекламных сообщений.')
            from telethon.tl.functions import messages as api
            if action=='ads':
                result=await self.tg(api.GetSponsoredMessagesRequest(peer=await self.tg.get_input_entity(peer)))
                ads=[]
                for item in getattr(result,'messages',[]):
                    ad=dict(token=item.random_id,title=item.title,text=item.message,url=item.url,
                            button=item.button_text,recommended=getattr(item,'recommended',False),
                            report=getattr(item,'can_report',False),
                            info='\n'.join(filter(None,[getattr(item,k,None) for k in ('sponsor_info','additional_info')])))
                    for attr in ('photo','media'):
                        obj=getattr(item,attr,None)
                        if obj:
                            with suppress(Exception):
                                data=await self.tg.download_media(obj,file=bytes,thumb=0)
                                if data and len(data)<=LIMIT:ad[attr]=data
                    ads.append(ad)
                return ads
            token=req['token']
            if action=='ad_report':
                return await self.tg(api.ReportSponsoredMessageRequest(random_id=token,option=req['option']))
            if action=='ad_view':
                return await self.tg(api.ViewSponsoredMessageRequest(random_id=token))
            return await self.tg(api.ClickSponsoredMessageRequest(random_id=token,media=req.get('media',False)))
        if action == 'history':
            msgs = await self.tg.get_messages(peer, limit=51, offset_id=int(req.get('before') or 0))
            for m in msgs[:50]:
                if m and m.sender and getattr(m,'sender_id',None):
                    self.senders[str(m.sender_id)]=m.sender
            while len(self.senders)>240:
                self.senders.pop(next(iter(self.senders)))
            return dict(messages=[message(m, display(peer),getattr(peer,'noforwards',False)) for m in reversed(msgs[:50]) if m],
                        more=len(msgs)>50)
        if action == 'read':
            if await self.tg.send_read_acknowledge(peer, max_id=int(req['msg'])) is False:
                raise Problem('Telegram не подтвердил прочтение.')
            return {}
        if action == 'photo':
            if req.get('big'):
                photo=await self.tg.download_profile_photo(peer,file=bytes,download_big=True)
                return dict(photo=photo if photo and len(photo)<=LIMIT else None)
            if key not in self.photos:
                photo = await self.tg.download_profile_photo(peer, file=bytes, download_big=False)
                if len(self.photos) >= 60:
                    self.photos.pop(next(iter(self.photos)))
                self.photos[key] = (photo
                                    if photo and len(photo)<256000 else None)
            return dict(photo=self.photos[key])
        if action == 'send':
            if getattr(peer,'broadcast',False):
                raise Problem('Каналы доступны только для чтения.')
            reply = dict(reply_to=int(req['reply'])) if req.get('reply') else {}
            upload = req.get('file')
            if upload:
                raw = base64.b64decode(upload['data'], validate=True)
                if not 0 < len(raw) <= LIMIT:
                    raise Problem('Файл должен быть от 1 байта до 8 МБ.')
                stream = io.BytesIO(raw)
                stream.name = filename(upload['name'])
                result = await self.tg.send_file(peer, stream, force_document=not upload.get('as_photo',False), **reply)
            else:
                text = req.get('text','')
                if not text.strip() or len(text.encode('utf-16-le'))>8192:
                    raise Problem('Введите сообщение до 4096 символов.')
                result = await self.tg.send_message(peer, text, parse_mode=None, link_preview=False, **reply)
            self.rev += 1
            return dict(message=message(result))
        if action in ('preview','download'):
            m = await self.tg.get_messages(peer, ids=int(req['msg']))
            label, allowed = attachment(m)
            if not allowed or getattr(peer,'noforwards',False):
                raise Problem('Это вложение недоступно.')
            if action=='preview':
                if not is_picture(m):
                    raise Problem('Нет изображения.')
                sizes = getattr(getattr(m,'photo',None),'sizes',None) or getattr(getattr(m,'document',None),'thumbs',None) or []
                choices=[s for s in sizes if 0 < getattr(s,'w',0) <= 640 and 0 < getattr(s,'h',0) <= 640
                         and type(s).__name__ in ('PhotoSize','PhotoCachedSize','PhotoSizeProgressive')]
                if choices:
                    chosen=max(choices,key=lambda s:s.w*s.h)
                    return dict(content=await self.tg.download_media(m,file=bytes,thumb=chosen))
                if m.file.size>512*1024:
                    return dict(content=None)
                return dict(content=await self.tg.download_media(m,file=bytes))
            raw = await self.tg.download_media(m, file=bytes)
            if not raw or len(raw)>LIMIT:
                raise Problem('Не удалось получить файл до 8 МБ.')
            return dict(name=label, content=raw)
        raise Problem('Неизвестная команда.')


import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
import importlib.util

DEMO = [
    ('Вы', 'Знаешь, с чего я тебе пишу? С компьютера на Windows 7.'),
    ('ChatGPT', 'А синяя иконка на панели задач — это ещё Skype?'),
    ('Вы', 'Это Telegram. Я только иконку поменял. А можно сделать так, чтобы и внутри было как в 2013–2014 годах?'),
    ('ChatGPT', 'Давай оставим список слева, поставим время напротив имени и вернём большую зелёную кнопку отправки. Как назовём?'),
    ('Вы', 'AeroTalk. И давай спрячем в коде «Соню» из Workspace Workers.'),
    ('ChatGPT', 'Того сотрудника, который уснул у монитора? Можно собрать его портрет из букв и знаков.'),
    ('Вы', 'Да. У него даже во сне рабочий день не заканчивается.'),
    ('ChatGPT', 'Тогда пусть в поиске его можно будет найти по слову Sleepyhead.'),
]


def demo_messages():
    return [dict(id=-1-i,name=name, out=name=='Вы', text=text, day='История проекта · инсценировка',
                 time='21:%02d' % (10+i)) for i,(name,text) in enumerate(DEMO)]


from collections import OrderedDict
from functools import lru_cache
import tkinter.font as tkfont
import math
import zlib

THEME = json.loads((ROOT/'theme.json').read_text('utf8'))
SLEEP = (ROOT/'sleep.png').read_bytes()
DUSK = (ROOT/'dusk.png').read_bytes()
MAX_PIXELS = 24000000
MAX_EDGE = 16000
WHITE='#ffffff'
INK='#243d4e'
BLUE='#007eb5'
GRAY='#597588'
FAMILY='Segoe UI' if sys.platform=='win32' else 'Open Sans'

try:
    from PIL import Image, ImageOps
except ImportError:
    Image=ImageOps=None


def check_bounds(w,h):
    if min(w,h)<1 or max(w,h)>MAX_EDGE or w*h>MAX_PIXELS:
        raise Problem('Изображение слишком велико. Предел 24 Мп и 16 000 точек по стороне.')


def decode(source):
    if not source or len(source)>LIMIT:
        raise Problem('Файл недоступен или больше 8 МБ.')
    if Image is None:
        raise Problem('Для этого формата запустите Start.cmd с поддержкой Pillow.')
    try:
        with Image.open(io.BytesIO(source),formats=('PNG','JPEG','BMP','WEBP','GIF')) as im:
            check_bounds(*im.size)
            im.seek(0)
            result=ImageOps.exif_transpose(im)
            if result.mode not in ('RGB','RGBA'):
                result=result.convert('RGBA' if 'transparency' in result.info or 'A' in result.mode else 'RGB')
            result.load()
            return result
    except Problem:
        raise
    except Exception as exc:
        raise Problem('Не удалось прочитать изображение. Можно сохранить оригинал.') from exc


def fit_size(size, bounds, enlarge=False):
    w,h=size
    ratio=min(bounds[0]/w,bounds[1]/h)
    if not enlarge:ratio=min(1.,ratio)
    return max(1,round(w*ratio)),max(1,round(h*ratio))


def encoded(im,size):
    if im.size!=size:
        im=im.resize(size,Image.Resampling.LANCZOS,reducing_gap=2.)
    stream=io.BytesIO()
    im.save(stream,format='PNG',compress_level=2)
    return stream.getvalue()


def windows_local_png(path):
    """Use Windows GDI+ for local JPEG/BMP in demos without Pillow."""
    import tempfile
    import uuid
    P=ctypes.c_void_p
    U=ctypes.c_uint
    class Startup(ctypes.Structure):
        _fields_=[('version',U),('callback',P),('thread',ctypes.c_int),('codecs',ctypes.c_int)]
    gd=ctypes.WinDLL('gdiplus.dll')
    def method(name,*types):
        f=getattr(gd,name)
        f.argtypes=types
        f.restype=ctypes.c_int
        return f
    def check(code):
        if code:raise Problem('Windows не удалось открыть изображение.')
    token=P()
    pic=P()
    check(method('GdiplusStartup',P,P,P)(ctypes.byref(token),ctypes.byref(Startup(1,None,0,1)),None))
    try:
        check(method('GdipLoadImageFromFile',ctypes.c_wchar_p,P)(str(path.resolve()),ctypes.byref(pic)))
        w,h=U(),U()
        check(method('GdipGetImageWidth',P,P)(pic,ctypes.byref(w)))
        check(method('GdipGetImageHeight',P,P)(pic,ctypes.byref(h)))
        check_bounds(w.value,h.value)
        fmt=ctypes.create_string_buffer(uuid.UUID('557cf406-1a04-11d3-9a73-0000f81ef32e').bytes_le)
        with tempfile.TemporaryDirectory() as d:
            output=Path(d)/'view.png'
            check(method('GdipSaveImageToFile',P,ctypes.c_wchar_p,P,P)(pic,str(output),fmt,None))
            return output.read_bytes()
    finally:
        if pic:method('GdipDisposeImage',P)(pic)
        gd.GdiplusShutdown.argtypes=[P]
        gd.GdiplusShutdown.restype=None
        gd.GdiplusShutdown(token)


def native_picture(data):
    # The standalone demo can show local PNG and GIF images with plain Tcl/Tk.
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        check_bounds(int.from_bytes(data[16:20],'big'),int.from_bytes(data[20:24],'big'))
    elif data.startswith((b'GIF87a',b'GIF89a')):
        check_bounds(int.from_bytes(data[6:8],'little'),int.from_bytes(data[8:10],'little'))
    else:
        raise Problem('Этот формат требует Pillow. В распакованном архиве запустите Start.cmd.')
    return tk.PhotoImage(data=base64.b64encode(data).decode())


def tk_image(raw,bounds=None):
    if Image is None:
        p=native_picture(raw)
        if bounds:
            step=max(1,math.ceil(max(p.width()/bounds[0],p.height()/bounds[1])))
            if step>1:p=p.subsample(step)
        return p
    im=decode(raw)
    size=fit_size(im.size,bounds) if bounds else im.size
    return native_picture(encoded(im,size))


def safe_picture_name(raw, name):
    suffix=('.png' if raw.startswith(b'\x89PNG') else '.gif' if raw.startswith(b'GIF')
            else '.webp' if raw.startswith(b'RIFF') else '.bmp' if raw.startswith(b'BM') else '.jpg')
    return filename(Path(filename(name)).stem) + suffix


def save_bytes(raw,name,parent):
    path=filedialog.asksaveasfilename(parent=parent,initialfile=filename(name),confirmoverwrite=True)
    if path:
        try:Path(path).write_bytes(raw)
        except OSError:messagebox.showerror('Сохранение','Не удалось записать файл.',parent=parent)


class Viewer:
    def __init__(self,parent,raw,name,converted=None):
        self.raw=raw
        self.name=safe_picture_name(raw,name)
        self.image=decode(raw) if Image is not None else native_picture(converted or raw)
        self.size=self.image.size if Image is not None else (self.image.width(),self.image.height())
        self.scale=None
        self.job=None
        top=self.win=tk.Toplevel(parent)
        top.title(self.name+'   —   AeroTalk')
        top.transient(parent)
        ww=max(380,min(parent.winfo_screenwidth()-80, max(690,self.size[0]+30),1080))
        hh=max(300,min(parent.winfo_screenheight()-110,max(480,self.size[1]+85),820))
        top.geometry('%dx%d+%d+%d'%(ww,hh,max(0,(parent.winfo_screenwidth()-ww)//2),max(0,(parent.winfo_screenheight()-hh)//2-20)))
        top.minsize(530,300)
        footer=tk.Frame(top,bg='#e5f4fb',padx=9,pady=8)
        footer.pack(side='bottom',fill='x')
        for txt,fn,width in [('−',lambda:self.zoom(.8),3),('+',lambda:self.zoom(1.25),3),('100%',lambda:self.set_scale(1.),6),('Вписать',lambda:self.set_scale(None),9)]:
            ttk.Button(footer,text=txt,command=fn,width=width).pack(side='left',padx=2)
        ttk.Button(footer,text='Сохранить как…',command=lambda:save_bytes(raw,self.name,top)).pack(side='right',padx=3)
        self.info=tk.Label(footer,bg=footer['bg'],fg=GRAY)
        self.info.pack(side='left',padx=8)
        c=self.canvas=tk.Canvas(top,bg='#172934',highlightthickness=0,cursor='fleur')
        c.pack(fill='both',expand=True)
        c.bind('<Configure>',self.resize)
        c.bind('<MouseWheel>',lambda e:self.zoom(1.25 if e.delta>0 else .8))
        c.bind('<Button-4>',lambda e:self.zoom(1.25))
        c.bind('<Button-5>',lambda e:self.zoom(.8))
        c.bind('<Button-1>',lambda e:c.scan_mark(e.x,e.y))
        c.bind('<B1-Motion>',lambda e:c.scan_dragto(e.x,e.y,gain=1))
        c.bind('<Double-Button-1>',lambda e:self.set_scale(None if self.scale is not None else 1.))
        top.bind('<Escape>',lambda e:top.destroy())
        top.bind('<Control-s>',lambda e:save_bytes(raw,self.name,top))
        top.focus_set()

    def resize(self,event):
        if self.job:self.win.after_cancel(self.job)
        self.job=self.win.after(70,self.paint)

    def set_scale(self,scale):
        self.scale=scale
        self.paint()

    def zoom(self,k):
        self.set_scale(getattr(self,'actual',1)*k)

    def paint(self):
        self.job=None
        c=self.canvas
        w,h=c.winfo_width(),c.winfo_height()
        a,b=self.size
        target=self.scale or min(1.,(w-12)/a,(h-12)/b)
        target=min(max(.025,target),6.,math.sqrt(MAX_PIXELS/(a*b)),MAX_EDGE/max(a,b))
        size=max(1,round(a*target)),max(1,round(b*target))
        if Image is not None:
            self.pic=native_picture(encoded(self.image,size))
        else:
            if target>=1:
                k=max(1,min(int(math.sqrt(MAX_PIXELS/(a*b))),math.ceil(target) if target>getattr(self,'actual',0) else math.floor(target)))
                self.pic=self.image.zoom(k) if k>1 else self.image
            else:
                k=max(1,math.floor(1/target) if target>getattr(self,'actual',1.) and self.scale else math.ceil(1/target))
                self.pic=self.image.subsample(k)
        self.actual=self.pic.width()/a
        self.info.config(text='%d × %d   ·   %d%%'%(a,b,round(self.actual*100)))
        x,y=max(w,self.pic.width()),max(h,self.pic.height())
        c.delete('all')
        c.create_image(x//2,y//2,image=self.pic)
        c.configure(scrollregion=(0,0,x,y))
        c.xview_moveto((x-w)/2/x)
        c.yview_moveto((y-h)/2/y)


@lru_cache(maxsize=256)
def shades(a,b,n):
    start=bytes.fromhex(a[1:])
    end=bytes.fromhex(b[1:])
    return ['#%02x%02x%02x'%tuple(round(x+(y-x)*j/max(1,n-1)) for x,y in zip(start,end)) for j in range(n)]


def gradient(c,x,y,w,h,a,b):
    for i,color in enumerate(shades(a,b,h)):
        c.create_line(x,y+i,x+w,y+i,fill=color)


def rect(c,x,y,w,h,bg,outline=''):
    c.create_rectangle(x,y,x+w-1,y+h-1,fill=bg,outline=outline)


def gloss(c,x,y,w,h,green=False):
    border,a,b,d,e=('#509622','#ade96a','#87d345','#63b526','#56a119') if green else ('#8bbdd5',WHITE,'#f8fcff','#e1eff8','#f1faff')
    rect(c,x+2,y,w-4,h,border)
    rect(c,x,y+2,w,h-4,border)
    rect(c,x+1,y+1,w-2,h-2,WHITE,border)
    gradient(c,x+2,y+2,w-4,h//2-2,a,b)
    gradient(c,x+2,y+h//2,w-4,h-h//2-2,d,e)


def clip(text,font,width):
    text=' '.join(str(text).split())
    if font.measure(text)<=width:return text
    lo,hi=0,len(text)
    while hi-lo>1:
        mid=(hi+lo)//2
        if font.measure(text[:mid]+'…')<=width:lo=mid
        else:hi=mid
    return text[:lo]+'…'


def wrap_text(text,font,width):
    result=[]
    for part in text.replace('\t','    ').split('\n'):
        if not part:result.append('')
        while part:
            n=min(len(part),max(1,width//6))
            while n<len(part) and font.measure(part[:n])<=width:n=min(len(part),n*2)
            if n==len(part) and font.measure(part)<=width:
                result.append(part)
                break
            lo,hi=1,n
            while hi-lo>1:
                mid=(lo+hi)//2
                if font.measure(part[:mid])<=width:lo=mid
                else:hi=mid
            cut=part.rfind(' ',0,lo+1)
            if cut<=0:cut=lo
            result.append(part[:cut])
            part=part[cut:].lstrip(' ')
    return result


def icon(c,x,y,photo):
    return c.create_image(x,y,image=photo,anchor='nw')


def label(c,x,y,txt,font,color=INK,anchor='w'):
    return c.create_text(x,y,text=txt,font=font,fill=color,anchor=anchor)


class Surface(tk.Canvas):
    def __init__(self,parent,**opts):
        super().__init__(parent,bg=WHITE,highlightthickness=0,bd=0,**opts)
        self.targets=[]
        self.bind('<Button-1>',self.press)
        self.bind('<Motion>',self.hover)
        self.bind('<Leave>',lambda _:self.config(cursor=''))

    def start(self):
        self.delete('all')
        self.targets.clear()

    def hit(self,x,y,w,h,action):
        self.targets.append((x,y,x+w,y+h,action))

    def action_at(self,x,y):
        for a,b,r,d,action in reversed(self.targets):
            if a<=x<r and b<=y<d:return action

    def press(self,e):
        fn=self.action_at(e.x,e.y)
        if fn:fn()

    def hover(self,e):
        self.config(cursor='hand2' if self.action_at(e.x,e.y) else '')


class Stream(Surface):
    def __init__(self,parent,draw,step):
        super().__init__(parent)
        self.draw=draw
        self.step=step
        self.total=self.offset=0
        self.drag=None
        self.track=None
        self.bind('<ButtonRelease-1>',self.end_drag)
        self.bind('<B1-Motion>',self.move)
        self.bind('<MouseWheel>',lambda e:self.scroll(self.step*(-1 if e.delta>0 else 1)))
        self.bind('<Button-4>',lambda e:self.scroll(-self.step))
        self.bind('<Button-5>',lambda e:self.scroll(self.step))

    @property
    def limit(self):
        return max(0,self.total-self.winfo_height())

    def scroll(self,step):
        self.offset=max(0,min(self.limit,self.offset+step))
        self.draw()
        if hasattr(self,'after_scroll'):self.after_scroll()

    def bar(self):
        self.track=None
        if not self.limit:return
        x=self.winfo_width()-11
        h=self.winfo_height()
        knob=min(h,max(32,h*h//self.total))
        top=round(self.offset/self.limit*(h-knob))
        rect(self,x,0,11,h,'#f4f9fb')
        rect(self,x+1,top,10,knob,'#c7dfec','#a8c6d6')
        for i in (-3,0,3):self.create_line(x+3,top+knob//2+i,x+9,top+knob//2+i,fill='#90afbe')
        self.track=(x,top,knob)

    def end_drag(self,_):
        self.drag=None

    def press(self,e):
        if self.track and e.x>=self.track[0]:
            _,top,size=self.track
            if top<=e.y<=top+size:self.drag=e.y-top
            else:self.scroll(self.winfo_height()*(1 if e.y>top else -1))
        else:super().press(e)

    def move(self,e):
        if self.drag is not None and self.track:
            y=e.y-self.drag
            self.scroll(round(self.limit*y/max(1,self.winfo_height()-self.track[2]))-self.offset)


def ad_link(url):
    if not url or re.search(r'[\\\s\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]',url):
        return False
    try:
        parts=urlsplit(url)
        return bool(parts.scheme in ('http','https') and parts.hostname and parts.username is None and parts.port!=0)
    except ValueError:
        return False


class Desktop:
    def __init__(self,root):
        self.root=root
        root.title('AeroTalk 0.4.0   •   Desktop')
        root.geometry('%dx%d'%(min(1140,root.winfo_screenwidth()-60),min(765,root.winfo_screenheight()-100)))
        root.minsize(800,542)
        root.option_add('*Font','{%s} -13'%FAMILY)
        root.config(background='#b2cfdf')
        self.loop=asyncio.new_event_loop()
        self.thread=threading.Thread(target=self.loop.run_forever,daemon=True)
        self.thread.start()
        self.client=Client()
        self.login_box=None
        self.closing=False
        self.generation=0
        self.icons={}
        self.fonts={}
        self.big=self.compact=False
        self.pending_resize=None
        self.popup_timer=None
        self.viewers=[]
        root.iconphoto(True,self.pic('app'))
        self.top=Surface(root)
        self.side=Surface(root)
        self.list=Stream(root,self.draw_list,65)
        self.body=Stream(root,self.draw_history,65)
        self.banner=Surface(root)
        self.body.after_scroll=self.mark_read
        root.bind('<Escape>',lambda e:self.reply(None) if self.current in self.replies else None)
        root.bind('<FocusIn>',lambda e:root.after_idle(self.mark_read))
        self.bottom=Surface(root)
        self.search=tk.Entry(self.side,bd=0,highlightthickness=0,relief='flat',fg=INK,bg=WHITE,font=self.font(13))
        self.search_hint=tk.Label(self.side,text='Поиск по имени или чату',bg=WHITE,fg='#7d94a3',anchor='w',font=self.font(13),bd=0)
        self.search_hint.bind('<Button-1>',lambda e:self.search.focus_set())
        self.search.bind('<FocusIn>',lambda e:self.search_hint.place_forget())
        self.search.bind('<FocusOut>',lambda e:self.draw_side())
        self.search.bind('<KeyRelease>',self.filter)
        self.search.bind('<Escape>',lambda e:self.clear_search())
        self.entry=tk.Text(self.bottom,bd=0,highlightthickness=0,padx=8,pady=7,bg=WHITE,
                           fg=INK,font=self.font(14),wrap='word',undo=True)
        self.entry.bind('<Return>',self.enter)
        self.entry.bind('<<Modified>>',self.modified)
        self.placeholder=tk.Label(self.entry,text='Напишите сообщение…',fg='#7d94a3',bg=WHITE,font=self.font(14),bd=0)
        self.placeholder.bind('<Button-1>',lambda e:self.entry.focus_set())
        self.hint=tk.Label(root,fg='#70551b',bg='#fff7d9',padx=11,pady=6,bd=1,relief='solid',font=self.font(13))
        self.hint.bind('<Button-1>',lambda _:self.hint.place_forget())
        self.status=tk.StringVar()
        self.status.trace_add('write',self.alert)
        self.body.bind('<Button-3>',self.context)
        root.bind('<Control-k>',lambda e:self.search.focus_set())
        root.bind('<Control-f>',lambda e:self.find())
        root.bind('<F5>',lambda e:self.sync(True))
        root.bind('<Configure>',self.resize)
        root.protocol('WM_DELETE_WINDOW',self.quit)
        self.reset(True)
        root.after(4000,self.tick)

    def pic(self,key):
        if key not in self.icons:self.icons[key]=tk.PhotoImage(data=THEME[key])
        return self.icons[key]

    def font(self,size,bold=False):
        key=size,bold
        if key not in self.fonts:
            self.fonts[key]=tkfont.Font(family=FAMILY,size=-size,weight='bold' if bold else 'normal')
        return self.fonts[key]

    def alert(self,*args):
        if self.popup_timer:self.root.after_cancel(self.popup_timer)
        self.hint.place_forget()
        if self.status.get():
            self.hint.config(text=self.status.get(),wraplength=430)
            self.hint.place(relx=1,rely=1,x=-18,y=-129,anchor='se')
            self.hint.lift()
            self.popup_timer=self.root.after(5500,self.hint.place_forget)

    def modified(self,event=None):
        if self.entry.edit_modified():self.entry.edit_modified(False)
        if self.entry.get('1.0','end-1c'):self.placeholder.place_forget()
        else:self.placeholder.place(x=9,y=7)

    def resize(self,e):
        if e.widget!=self.root or self.closing:return
        if self.pending_resize:self.root.after_cancel(self.pending_resize)
        self.pending_resize=self.root.after(35,self.layout)

    def layout(self):
        self.pending_resize=None
        w,h=self.root.winfo_width(),self.root.winfo_height()
        if w<600 or h<300:return
        self.left=min(342,max(259,round(w*.26)))
        a=self.left
        self.top.place(x=0,y=0,width=w,height=138)
        self.side.place(x=0,y=138,width=a-1,height=h-138)
        self.list.place(x=0,y=227,width=a-1,height=h-265)
        self.bottom.place(x=a,y=h-123,width=w-a,height=123)
        self.position_history(w,h)
        self.search.place(x=42,y=19,width=a-80,height=22)
        self.entry.place(x=18,y=40,width=w-a-163,height=68)
        self.root.after_idle(self.refresh)

    def position_history(self,w,h):
        a=self.left
        self.banner_height=0
        if self.ads and self.lookup.get(self.current,{}).get('bot'):
            lines=self.ad_lines(self.ads[0],w-a)
            self.banner_height=62+20*len(lines)
            self.banner.place(x=a,y=138,width=w-a,height=self.banner_height)
            self.banner.start()
            self.paint_ad(self.banner,self.ads[0],0,w-a,lines,True)
        else:self.banner.place_forget()
        self.body.place(x=a,y=138+self.banner_height,width=w-a,height=max(1,h-261-self.banner_height))

    def refresh(self):
        if self.closing:return
        self.draw_top()
        self.draw_side()
        self.draw_list()
        self.draw_bottom()
        self.render(True)

    def reset(self,demo):
        self.generation+=1
        for win in self.viewers:
            if win.winfo_exists():win.destroy()
        self.viewers=[]
        if getattr(self,'popup_menu',None):
            self.popup_menu.destroy()
            self.popup_menu=None
        self.demo=demo
        self.seq=0
        self.rev=-1
        self.drafts={}
        self.replies={}
        self.reading=set()
        self.ad_cache={}
        self.fetching=set()
        self.ads=[]
        self.seen=set()
        self.banner_height=0
        self.last_post=0
        self.syncing=self.sending=self.contacts=False
        self.chats=[dict(id='demo',name='ChatGPT',contact=True,status='demo',detail='Демо · диалог о AeroTalk',
                         preview='Фото · Сумерки.png',time='21:18',unread=0)] if demo else []
        self.me=dict(name='Вы',id='self',status='online',detail='На связи' if demo else 'Подключение…')
        self.current='demo' if demo else None
        self.rows=demo_messages() if demo else []
        self.lookup={c['id']:c for c in self.chats}
        self.more=False
        self.pending=set()
        self.avatars=OrderedDict()
        self.thumbs=OrderedDict()
        self.local=OrderedDict()
        self.local_id=0
        self.converted={}
        if demo:
            self.local[0]=DUSK
            self.thumbs[('demo',0)]=tk_image(DUSK,(204,124))
            self.rows.append(dict(id=0,out=False,name='ChatGPT',text='А для пробной аватарки я бы взял вот этот закат.',
                                  time='21:18',day=self.rows[-1]['day'],image=True,download=True,file='Сумерки.png'))
        self.body.offset=0
        self.list.offset=0
        self.blocks=[]
        self.row_hits=[]
        self.query=''
        self.match=None
        self.search.delete(0,'end')
        self.entry.config(state='normal')
        self.entry.delete('1.0','end')
        self.entry.edit_reset()
        self.entry.edit_modified(False)
        self.filter()
        self.controls()
        self.modified()
        self.layout()
        if not demo:self.sync(True)

    def button(self,c,x,y,w,h,txt,fn,art=None,green=False):
        gloss(c,x,y,w,h,green)
        f=self.font(14 if green else 13,green)
        gap=6 if txt and art else 0
        aw=17 if art else 0
        pos=x+(w-f.measure(txt)-aw-gap)//2
        if art and not green:
            icon(c,pos,y+(h-17)//2,self.pic(art))
            pos+=aw+gap
        if green:
            label(c,pos,y+h//2+1,txt,f,'#508829')
            icon(c,x+w-26,y+(h-17)//2,self.pic(art))
        label(c,pos,y+h//2,txt,f,WHITE if green else '#17628b')
        c.hit(x,y,w,h,fn)

    def avatar(self,c,x,y,key,n,dot=None):
        face=self.avatars.get(key)
        index=0 if key==self.me['id'] else 1 if key=='demo' else zlib.crc32(str(key).encode())%7
        photo=face[n] if face else self.pic('sky%d_%d'%(index,n))
        rect(c,x+1,y+1,n+4,n+4,'#c7dce5')
        rect(c,x,y,n+4,n+4,WHITE,'#a8bdc9')
        icon(c,x+2,y+2,photo)
        if dot:icon(c,x+n-7,y+n-7,self.pic(dot))
        c.hit(x,y,n+4,n+4,lambda:self.view_avatar(key,index))
        if not self.demo and key and key not in self.avatars:
            info=self.lookup.get(key,self.me if key==self.me['id'] else {})
            if info.get('has_photo',True):self.load_avatar(key)

    def load_avatar(self,key):
        pending=('avatar',key)
        if pending in self.pending or len(self.pending)>=4:return
        self.pending.add(pending)
        def done(r):
            self.pending.discard(pending)
            raw=r.get('photo')
            try:
                face={n:tk_image(raw,(n,n)) for n in (31,36,51)} if raw else None
            except Exception:face=None
            self.avatars[key]=face
            if len(self.avatars)>180:self.avatars.popitem(last=False)
            self.draw_top()
            self.draw_list()
            self.draw_history()
        self.call('photo',done,lambda _:done({}),peer=key)

    def view_avatar(self,key,index):
        def show(r):
            raw=r.get('photo') or base64.b64decode(THEME['sky%d_216'%index])
            self.show_image(raw,'Аватар')
        if self.demo or not key or not self.avatars.get(key):show({})
        else:self.call('photo',show,peer=key,big=True)

    def draw_top(self):
        c=self.top
        if c.winfo_width()<600:return
        c.start()
        w=c.winfo_width()
        a=self.left
        gradient(c,0,0,w,25,'#4ecdfb','#0eade5')
        gradient(c,0,25,w,25,'#079dd8','#008ac3')
        c.create_line(0,0,w,0,fill='#abebff')
        icon(c,15,8,self.pic('logo'))
        label(c,58,26,'AeroTalk',self.font(21,True),'#0074a1')
        label(c,58,25,'AeroTalk',self.font(21,True),WHITE)
        left=183
        for txt,action in [('Переписка',self.chat_menu),('Вид',self.view_menu),('Справка',self.help)]:
            tw=self.font(13).measure(txt)+24
            label(c,left+tw//2,25,txt,self.font(13),WHITE,'center')
            c.hit(left,0,tw,50,lambda x=left,fn=action:fn(x))
            left+=tw
        label(c,w-165,25,'Деморежим' if self.demo else 'Telegram',self.font(12),WHITE,'e')
        self.button(c,w-146,10,131,30,'Войти в Telegram' if self.demo else 'Выйти из аккаунта',self.account)
        gradient(c,0,50,a,88,'#effbff','#dcf2ff')
        gradient(c,a,50,w-a,88,WHITE,'#f0faff')
        c.create_line(a-1,50,a-1,138,fill='#a8c9da')
        c.create_line(0,137,w,137,fill='#b0d1e2')
        chat=self.lookup.get(self.current)
        for x,p,width in [(16,self.me,a-24),(a+22,chat,w-a-195)]:
            if not p:
                label(c,x,93,'Выберите чат',self.font(18,True),'#144263')
                continue
            self.avatar(c,x,66,p['id'],51)
            f=self.font(18 if x==16 else 20,True)
            label(c,x+67,81,clip(p['name'],f,width-72),f,'#154464')
            delta=0
            if p.get('status'):
                icon(c,x+67,101,self.pic({'online':'on','demo':'demo'}.get(p['status'],'off')))
                delta=20
            label(c,x+67+delta,108,clip(p['detail'],self.font(13),width-70-delta),self.font(13),GRAY)
        self.button(c,w-149,78,87,32,'Найти',self.find,'search')
        self.button(c,w-56,78,40,32,'',lambda:self.sync(True),'refresh')

    def draw_side(self):
        c=self.side
        w,h=c.winfo_width(),c.winfo_height()
        if w<100:return
        c.start()
        rect(c,0,0,w,90,'#f5fafd')
        rect(c,12,12,w-24,36,WHITE,'#a6c3d5')
        icon(c,21,21,self.pic('search'))
        if self.search.get():
            label(c,w-28,30,'×',self.font(17),GRAY,'center')
            c.hit(w-40,13,28,34,self.clear_search)
            self.search_hint.place_forget()
        else:
            if self.root.focus_get()!=self.search:self.search_hint.place(x=42,y=19,height=22,width=w-80)
            self.search_hint.lift()
        width=(w-24)//2
        c.create_line(0,88,w,88,fill='#b6ccda')
        for i,txt in enumerate(('Недавние','Контакты')):
            x=12+i*width
            active=i==int(self.contacts)
            rect(c,x,57,width+1,32,WHITE,'#b3ccdc')
            if active:
                rect(c,x+1,58,width-1,3,'#11aae1')
                c.create_line(x+1,88,x+width,88,fill=WHITE)
            else:gradient(c,x+1,58,width-1,30,WHITE,'#deedf6')
            label(c,x+width//2,73,txt,self.font(13,active),BLUE if active else '#3f647a','center')
            c.hit(x,57,width,32,lambda t=bool(i):self.switch(t))
        gradient(c,0,h-38,w,38,WHITE,'#e3f1fa')
        c.create_line(0,h-38,w,h-38,fill='#bed4e1')
        label(c,13,h-19,('Контакты' if self.contacts else 'Чаты')+' · '+str(len(self.visible)),self.font(12),GRAY)
        icon(c,w-100,h-27,self.pic('refresh'))
        label(c,w-78,h-19,'Обновить',self.font(12),BLUE)
        c.hit(w-110,h-38,110,38,lambda:self.sync(True))

    def draw_list(self):
        c=self.list
        w,h=c.winfo_width(),c.winfo_height()
        if w<120:return
        c.start()
        rh=47 if self.compact else 65
        c.total=len(self.visible)*rh+6
        c.offset=min(c.limit,c.offset)
        end=w-(12 if c.limit else 0)
        if not self.visible:label(c,w//2,30,'Нет совпадений' if self.search.get() else 'Нет чатов',self.font(13),GRAY,'center')
        for i in range(c.offset//rh,min(len(self.visible),2+(c.offset+h)//rh)):
            row=self.visible[i]
            key=row['id']
            y=i*rh-c.offset+3
            if key==self.current:
                gradient(c,0,y,end,rh,'#e3f7ff','#c6eaff')
                c.create_line(0,y,end,y,fill='#aed9ed')
                c.create_line(0,y+rh-1,end,y+rh-1,fill='#aed9ed')
                rect(c,0,y,3,rh,'#06a6dc')
            dot={'online':'on','offline':'off','demo':'demo'}.get(row.get('status'))
            c.hit(0,y,end,rh,lambda k=key:self.choose(k))
            self.avatar(c,14,y+(rh-40)//2,key,36,dot)
            label(c,67,y+22,clip(row['name'],self.font(14,True),end-137),self.font(14,True),'#204863')
            label(c,end-14,y+22,row.get('time',''),self.font(12),GRAY,'e')
            if not self.compact:
                count=row.get('unread',0)
                preview=row.get('detail') if self.contacts else row.get('preview','')
                label(c,67,y+44,clip(preview,self.font(13),end-83-(43 if count else 0)),self.font(13),GRAY)
                if count:
                    rect(c,end-46,y+35,34,19,'#129ed8')
                    label(c,end-29,y+44,str(count) if count<100 else '99+',self.font(12,True),WHITE,'center')

        c.bar()

    def draw_bottom(self):
        c=self.bottom
        w=c.winfo_width()
        if w<300:return
        c.start()
        gradient(c,0,0,w,123,'#f7fcff','#e1f1f9')
        c.create_line(0,0,w,0,fill='#b6d2e0')
        x=16
        for txt,art,fn in [('Смайлики','smile',self.smile),('Фото','camera',lambda:self.upload(True)),
                           ('Отправить файл','clip',lambda:self.upload(False))]:
            icon(c,x,10 if art=='smile' else 11,self.pic(art))
            label(c,x+24,20,txt,self.font(13),BLUE)
            size=self.font(13).measure(txt)+29
            c.hit(x,4,size,30,fn)
            x+=size+12
        if self.current in self.replies:
            target=self.replies[self.current]
            text='× Ответ: '+target['name']+' · '+(target['text'] or target.get('file',''))
            label(c,x,20,clip(text.replace('\n',' '),self.font(12),w-x-10),self.font(12),BLUE)
            c.hit(x,2,w-x,33,lambda:self.reply(None))
        elif w>x+205:label(c,w-16,20,'Shift + Enter для новой строки',self.font(12),GRAY,'e')
        rect(c,16,38,w-159,72,WHITE,'#92b8ce')
        c.create_line(17,39,w-144,39,fill='#e8f2f7')
        self.button(c,w-133,71,117,39,'Отправить' if not self.sending else 'Отправка',self.submit,'send',True)

    def clear_search(self):
        self.search.delete(0,'end')
        self.filter()

    def switch(self,flag):
        self.contacts=flag
        self.filter()

    def filter(self,event=None,keep=False):
        q=self.search.get().strip().casefold()
        if event and q in ('соня','sleepyhead','sleepyhead - workspace workers'):
            self.search.delete(0,'end')
            q=''
            self.show_image(SLEEP,'Sleepyhead - Workspace Workers.png',True)
        self.visible=[c for c in self.chats if (c.get('contact') if self.contacts else not c.get('onlyContact'))
                      and q in (c['name']+' '+c.get('username','')).casefold()]
        if self.contacts:self.visible.sort(key=lambda c:c['name'].casefold())
        if not keep:self.list.offset=0
        self.draw_side()
        self.draw_list()

    def choose(self,key):
        if self.sending or key==self.current:return
        if self.current:self.drafts[self.current]=self.entry.get('1.0','end-1c')
        self.current=key
        self.ads=[]
        self.position_history(self.root.winfo_width(),self.root.winfo_height())
        self.seq+=1
        self.entry.config(state='normal')
        self.entry.delete('1.0','end')
        self.entry.insert('1.0',self.drafts.get(key,''))
        self.entry.edit_reset()
        self.modified()
        self.rows=[]
        self.match=None
        self.more=False
        self.draw_top()
        self.controls()
        self.render()
        self.history()
        self.fetch_ads()

    def controls(self):
        enabled=self.current and not self.sending and not self.lookup.get(self.current,{}).get('readonly')
        self.entry.config(state='normal' if enabled else 'disabled')
        text='Напишите сообщение…' if enabled else ('Отправка…' if self.sending else 'Только чтение' if self.current else 'Выберите чат')
        self.placeholder.config(text=text)
        self.draw_bottom()

    def render(self,keep=False):
        c=self.body
        if c.winfo_width()<100:return
        bottom=min(self.last_post,c.limit)-c.offset<15
        font=self.font(17 if self.big else 14)
        lh=max(20,font.metrics('linespace')+1)
        self.lineheight=lh
        self.blocks=[]
        width=c.winfo_width()-117
        y=36 if self.more else 0
        day=None
        for num,m in enumerate(self.rows):
            if day!=m['day']:
                day=m['day']
                self.blocks.append((y,34,None,day))
                y+=34
            lines=wrap_text(m['text'],font,width) if m['text'] else []
            if m.get('reply') is not None:
                source=next((r for r in self.rows if r['id']==m['reply']),None)
                quote=(source['text'] or source.get('file') or 'Фото') if source else 'Сообщение №'+str(m['reply'])
                lines.insert(0,clip('↳ '+quote.replace('\n',' '),font,width))
            height=max(62,43+lh*len(lines)+(163 if m.get('image') else 25 if m.get('file') else 0))
            self.blocks.append((y,height,num,lines))
            y+=height
        self.last_post=max(0,y+4-c.winfo_height())
        if not self.banner_height:
            for ad in self.ads:
                lines=self.ad_lines(ad,c.winfo_width())
                height=68+20*len(lines)+(94 if ad.get('media_pic') else 0)
                self.blocks.append((y,height,ad,lines))
                y+=height
        c.total=y+4
        if self.demo and c.limit and self.local_id==0:
            # Give the first visible demo message a complete top edge at startup.
            limit=c.limit
            next_y=next((sy for sy,_,_,_ in self.blocks if sy>=limit),limit)
            if next_y-limit<56:c.total+=next_y-limit
        if not keep or bottom:
            c.offset=c.limit if self.demo else (max(c.offset,self.last_post) if keep and self.ads else self.last_post)
        c.offset=min(c.limit,c.offset)
        self.draw_history()

    def draw_history(self):
        c=self.body
        w,h=c.winfo_width(),c.winfo_height()
        if w<100 or not hasattr(self,'blocks'):return
        c.start()
        self.row_hits=[]
        self.visible_pics=[]
        end=w-(34 if c.limit else 24)
        if self.more:
            label(c,w//2,18-c.offset,'Показать более ранние сообщения',self.font(13),BLUE,'center')
            c.hit(0,-c.offset,w,36,lambda:self.history(True))
        if not self.rows and not self.ads:
            label(c,w//2,h//2,'История пуста' if self.current else 'Выберите чат слева',self.font(14),GRAY,'center')
        for sy,height,num,lines in self.blocks:
            y=sy-c.offset
            if y+height<0:continue
            if y>h:break
            if num is None:
                pad=self.font(12).measure(lines)//2+14
                c.create_line(23,y+17,w//2-pad,y+17,fill='#d5e7ee')
                label(c,w//2,y+17,lines,self.font(12),GRAY,'center')
                c.create_line(w//2+pad,y+17,end,y+17,fill='#d5e7ee')
                continue
            if isinstance(num,dict):
                self.paint_ad(c,num,y,w,lines)
                continue
            m=self.rows[num]
            if num==self.match:rect(c,18,y,end-13,height,'#fffae0')
            self.row_hits.append((y,y+height,m))
            out=m.get('out')
            key=self.me['id'] if out else m.get('sender') or self.current
            self.avatar(c,24,y+12,key,31)
            title=self.me['name'] if out else m['name']
            label(c,72,y+19,clip(title,self.font(13,True),end-145),self.font(13,True),'#528213' if out else '#007daf')
            label(c,end,y+19,m['time'],self.font(12),GRAY,'e')
            top=y+32
            for line in lines:
                if -25<top<h:label(c,72,top,line,self.font(17 if self.big else 14),INK,'nw')
                top+=self.lineheight
            if m.get('image') and -163<top<h:
                self.draw_photo(m,top+3)
            elif m.get('file') and not m.get('image'):
                icon(c,72,top+1,self.pic('clip'))
                txt=clip(m['file'],self.font(13),end-102)
                label(c,96,top+10,txt,self.font(13),BLUE if m.get('download') else GRAY)
                if m.get('download'):c.hit(72,top,end-72,22,lambda item=m:self.download(item))
            c.create_line(23,y+height-1,end,y+height-1,fill='#c7dce5',dash=(1,3))
        c.bar()
        if self.banner_height and self.ads:self.root.after_idle(self.mark_read)

    def draw_photo(self,m,top):
        c=self.body
        key=(self.current,m['id'])
        thumb=self.thumbs.get(key)
        if thumb:
            self.thumbs.move_to_end(key)
            self.visible_pics.append(thumb)
            w,h=thumb.width(),thumb.height()
            rect(c,72,top,w+8,h+8,WHITE,'#9bbed0')
            icon(c,76,top+4,thumb)
            c.hit(72,top,w+8,h+8,lambda:self.open_photo(m))
        else:
            rect(c,72,top,207,129,'#ecf8ff','#afd0e3')
            icon(c,167,top+36,self.pic('camera'))
            label(c,175,top+74,'Открыть фотографию' if key in self.thumbs else 'Загрузка…',self.font(13),BLUE,'center')
            c.hit(72,top,207,129,lambda:self.open_photo(m))
            if key not in self.thumbs and not self.demo:self.preview(key)
        label(c,72,top+148,clip(m['file'],self.font(12),200),self.font(12),GRAY)
        if m.get('download'):
            icon(c,287,top+139,self.pic('down'))
            label(c,310,top+148,'Сохранить',self.font(12),BLUE)
            c.hit(282,top+135,102,24,lambda:self.download(m))

    def preview(self,key):
        token=('thumb',key)
        if token in self.pending or len(self.pending)>=6:return
        self.pending.add(token)
        def done(r):
            self.pending.discard(token)
            try:self.thumbs[key]=tk_image(r['content'],(204,124)) if r.get('content') else None
            except Exception:self.thumbs[key]=None
            if len(self.thumbs)>48:self.thumbs.popitem(last=False)
            self.draw_history()
            self.draw_list()
        self.call('preview',done,lambda _:done({}),peer=key[0],msg=key[1])

    def show_image(self,data,name,egg=False,converted=None):
        try:
            view=Viewer(self.root,data,name,converted)
            self.viewers=[w for w in self.viewers if w.winfo_exists()]+[view.win]
            if egg:view.win.title('Sleepyhead - Workspace Workers   •   02:26   •   Сотрудник на месте. Сотрудник спит.')
        except Problem as ex:self.status.set(str(ex))
        except Exception:self.status.set('Не удалось показать файл. Попробуйте сохранить его.')

    def open_photo(self,m):
        if self.demo:
            data=self.local.get(m['id'])
            if data:self.show_image(data,m['file'],converted=self.converted.get(m['id']))
            else:self.status.set('Фотография больше не в памяти демо.')
            return
        key=self.current
        token=('open',key,m['id'])
        if token in self.pending:return
        self.pending.add(token)
        self.status.set('Открываю фотографию…')
        def fail(reason):
            self.pending.discard(token)
            self.status.set(reason)
        def done(r):
            fail('')
            if self.current==key:self.show_image(r['content'],r['name'])
        self.call('download',done,fail,peer=key,msg=m['id'])

    def download(self,m):
        if self.demo:
            raw=self.local.get(m['id'])
            if raw:save_bytes(raw,safe_picture_name(raw,m['file']),self.root)
            return
        def done(r):
            data=r['content']
            name=safe_picture_name(data,r['name']) if m.get('image') else r['name']
            save_bytes(data,name,self.root)
        self.call('download',done,peer=self.current,msg=m['id'])

    def popup(self,items,x,y):
        if getattr(self,'popup_menu',None):self.popup_menu.destroy()
        menu=self.popup_menu=tk.Menu(self.root,tearoff=False,font=self.font(13))
        for title,fn in items:
            if title is None:menu.add_separator()
            else:menu.add_command(label=title,command=fn,state='normal' if fn else 'disabled')
        try:menu.tk_popup(x,y)
        finally:
            menu.grab_release()


    def chat_menu(self,x):
        self.popup([('Найти в истории     Ctrl+F',self.find),('Показать ранее',lambda:self.history(True)) if self.more else
                    ('Обновить     F5',lambda:self.sync(True)),(None,None),
                    ('Фото…',lambda:self.upload(True)),('Файл…',self.upload),
                    ('Закрыть AeroTalk',self.quit)],self.root.winfo_rootx()+x,self.root.winfo_rooty()+50)

    def view_menu(self,x):
        def size():
            self.big=not self.big
            self.render(True)
        def compact():
            self.compact=not self.compact
            self.draw_list()
        self.popup([('Обычный текст' if self.big else 'Крупный текст',size),
                    ('Полный список' if self.compact else 'Компактный список',compact),
                    ('Поиск чатов     Ctrl+K',self.search.focus_set)],self.root.winfo_rootx()+x,self.root.winfo_rooty()+50)

    def help(self,x=0):
        messagebox.showinfo('О программе','AeroTalk Desktop 0.4.0\n\nНезависимый клиент Telegram. Диалог с ChatGPT написан для демо.\n\nФото открывается щелчком. Колесо меняет масштаб, Esc закрывает просмотр. Правый клик по сообщению открывает меню.\n\nВ демо изображения остаются в памяти окна. В Telegram отправка требует подтверждения для файлов и фото.')

    def context(self,e):
        for y,bottom,m in self.row_hits:
            if y<=e.y<bottom:
                def copy():
                    self.root.clipboard_clear()
                    self.root.clipboard_append(m['text'])
                items=[]
                if self.writable():items.append(('Ответить',lambda:self.reply(m)))
                if m['text']:items.append(('Копировать сообщение',copy))
                if m.get('image'):items.append(('Открыть фото',lambda:self.open_photo(m)))
                if m.get('download'):items.append(('Сохранить как…',lambda:self.download(m)))
                if items:self.popup(items,e.x_root,e.y_root)
                return

    def reply(self,m):
        if not self.writable():return
        if m is None:self.replies.pop(self.current,None)
        else:self.replies[self.current]=m
        self.draw_bottom()
        self.entry.focus_set()

    def smile(self):
        if not self.writable():return
        def pick(value):
            self.entry.insert('insert',value)
            self.entry.focus_set()
        self.popup([(s,lambda v=s:pick(v)) for s in ('☺',':)',':D',';)',':P','♥','☕','☀','★',':(')],
                   self.bottom.winfo_rootx()+15,self.bottom.winfo_rooty()-240)

    def find(self):
        if not self.current:return
        q=simpledialog.askstring('Поиск в истории','Повторите запрос для следующего совпадения',initialvalue=self.query,parent=self.root)
        if q is None:return
        index=self.match+1 if self.query==q and self.match is not None else 0
        self.query=q
        self.match=None
        if q:
            for i in range(len(self.rows)):
                num=(i+index)%len(self.rows)
                m=self.rows[num]
                if q.casefold() in (' '.join([m.get(k,'') for k in ('text','name','file')])).casefold():
                    self.match=num
                    start=next(y for y,h,n,lines in self.blocks if n==num)
                    self.body.offset=min(self.body.limit,max(0,start-20))
                    break
            if self.match is None:self.status.set('В загруженной истории совпадений нет.')
        self.draw_history()

    def tick(self):
        if self.closing:return
        if not self.demo and not self.syncing and not self.sending and self.client.rev!=self.rev:self.sync()
        self.root.after(4000,self.tick)

    def sync(self,manual=False):
        if self.demo:
            self.refresh()
            if manual:self.status.set('Деморежим. Изменения хранятся только в этом окне.')
            return
        if self.syncing:return
        self.syncing=True
        def fail(reason):
            self.syncing=False
            self.rev=self.client.rev
            self.status.set(reason)
        def done(data):
            self.syncing=False
            self.rev=data['rev']
            self.chats=data['chats']
            self.me=data['me']
            self.lookup={c['id']:c for c in self.chats}
            self.filter(keep=True)
            self.draw_top()
            self.controls()
            if self.current and not self.sending:self.history(keep=True)
        self.call('dialogs',done,fail,force=manual)

    def history(self,older=False,keep=False):
        if self.demo or not self.current:return
        self.seq+=1
        seq=self.seq
        def finish(data):
            if seq!=self.seq:return
            rows=data['messages']
            previous_offset=self.body.offset
            prev=self.body.total
            if older:self.rows=rows+self.rows
            elif keep and data['more'] and rows:self.rows=[r for r in self.rows if r['id']<rows[0]['id']]+rows
            else:self.rows=rows
            if not keep or not data["more"] or len(self.rows)<=50:self.more=data['more']
            if older:self.match=None
            self.render(keep or older)
            if older:
                self.body.offset=min(self.body.limit,max(0,previous_offset+self.body.total-prev))
                self.draw_history()
            else:self.mark_read()
        self.call('history',finish,peer=self.current,before=self.rows[0]['id'] if older and self.rows else 0)

    def fetch_ads(self):
        key=self.current
        chat=self.lookup.get(key,{})
        if self.demo or not (chat.get('readonly') or chat.get('bot')) or key in self.fetching:return
        def done(ads):
            self.fetching.discard(key)
            if key not in self.ad_cache:self.ad_cache[key]=(time.monotonic()+300,ads)
            if self.current!=key:return
            self.ads=ads[:1] if chat.get('bot') else ads
            for ad in self.ads:
                for attr,bounds in [('photo',(36,36)),('media',(190,90))]:
                    if ad.get(attr):
                        with suppress(Exception):ad[attr+'_pic']=tk_image(ad[attr],bounds)
            self.position_history(self.root.winfo_width(),self.root.winfo_height())
            self.root.after_idle(self.refresh)
        def fail(reason):
            self.fetching.discard(key)
            if self.current==key:self.status.set(reason)
        now=time.monotonic()
        self.ad_cache={k:v for k,v in self.ad_cache.items() if v[0]>now}
        if key in self.ad_cache:done(self.ad_cache[key][1])
        else:
            self.fetching.add(key)
            self.call('ads',done,fail,peer=key)

    def ad_lines(self,ad,w):
        return wrap_text(ad['text'],self.font(14),w-122)

    def paint_ad(self,c,ad,y,w,lines,bot=False):
        x=24 if bot else 72
        bottom=y+32+20*len(lines)
        extra=94 if ad.get('media_pic') and not bot else 0
        rect(c,14,y+2,w-38,bottom-y+extra+26,'#eef9ff')
        if ad.get('photo_pic'):icon(c,w-68 if bot else 24,y+9,ad['photo_pic'])
        prefix='Рекомендовано' if ad.get('recommended') else 'Реклама'
        label(c,x,y+18,clip(prefix+' · '+ad['title'],self.font(13,True),w-116),self.font(13,True),BLUE)
        for i,line in enumerate(lines):
            label(c,x,y+32+i*20,line,self.font(14),INK,'nw')
        c.hit(15,y+2,w-40,bottom-y-2,lambda:self.open_ad(ad))
        if extra:
            icon(c,x,bottom,ad['media_pic'])
            c.hit(x,bottom,190,90,lambda:self.open_ad(ad,True))
        label(c,x,bottom+extra+13,clip(ad['button'] or 'Открыть',self.font(13,True),w-275),self.font(13,True),BLUE)
        c.hit(x,bottom+extra,w-275,26,lambda:self.open_ad(ad))
        label(c,w-40,bottom+extra+13,'О рекламе  ▾',self.font(12),BLUE,'e')
        c.hit(w-170,bottom+extra,140,26,lambda:self.ad_menu(ad))
        if y>=0 and bottom<=c.winfo_height() and not bot:
            self.root.after_idle(lambda:self.view_ad(ad))

    def active(self):
        focus=self.root.focus_displayof()
        return bool(focus and focus.winfo_toplevel()==self.root and self.root.winfo_viewable())

    def view_ad(self,ad):
        token=ad['token']
        if self.closing or self.demo or token in self.seen or ad not in self.ads or not self.active():return
        if self.banner_height:
            if not self.banner.winfo_viewable() or self.banner_height>self.root.winfo_height()-261:return
        elif not any(n is ad and y>=self.body.offset and
                     y+32+20*len(lines)<=self.body.offset+self.body.winfo_height()
                     for y,_,n,lines in self.blocks):return
        self.seen.add(token)
        self.call('ad_view',lambda _:None,lambda _:self.seen.discard(token),peer=self.current,token=token)

    def open_ad(self,ad,media=False):
        url=ad['url']
        key=self.current
        if not ad_link(url):
            self.status.set('Неподдерживаемая рекламная ссылка.')
            return
        if not messagebox.askyesno('Реклама','Открыть ссылку?\n\n'+url,parent=self.root):return
        if key!=self.current or ad not in self.ads:return
        self.call('ad_click',lambda _:None,peer=key,token=ad['token'],media=media)
        parts=urlsplit(url)
        if parts.hostname in ('t.me','telegram.me') and re.fullmatch('/[a-zA-Z0-9_]+',parts.path) and not parts.query:
            for chat in self.chats:
                if chat.get('username','').lower()==parts.path[1:].lower():
                    self.choose(chat['id'])
                    return
        try:
            if webbrowser.open(url):return
        except Exception:pass
        self.status.set('Не удалось открыть ссылку.')

    def ad_menu(self,ad):
        key=self.current
        def report(option=b''):
            if self.current!=key or ad not in self.ads:return
            def result(r):
                if self.current!=key or ad not in self.ads:return
                if hasattr(r,'options'):
                    items=[(r.title,None)]+[(o.text,lambda opt=o.option:report(opt)) for o in r.options]
                    self.popup(items,*self.root.winfo_pointerxy())
                    return
                if type(r).__name__.endswith('AdsHidden'):
                    self.ad_cache.clear()
                    self.ads=[]
                    self.status.set('Реклама скрыта.')
                else:
                    self.ads=[a for a in self.ads if a is not ad]
                    if key in self.ad_cache:self.ad_cache[key]=(self.ad_cache[key][0],self.ads)
                    self.status.set('Жалоба отправлена.')
                self.position_history(self.root.winfo_width(),self.root.winfo_height())
                self.root.after_idle(self.refresh)
            self.call('ad_report',result,peer=key,token=ad['token'],option=option)
        items=[('О рекламодателе',lambda:messagebox.showinfo('О рекламодателе',ad['info'] or ad['title']))]
        if ad['report']:items.append(('Пожаловаться…',report))
        self.popup(items,*self.root.winfo_pointerxy())

    def mark_read(self):
        if self.demo or self.closing or not self.active():return
        for ad in self.ads:self.view_ad(ad)
        key=self.current
        chat=self.lookup.get(key,{})
        if not self.rows or not chat.get('unread') or self.body.offset<self.last_post-3:return
        last=self.rows[-1]['id']
        token=(key,last)
        if token in self.reading:return
        self.reading.add(token)
        def done(_):
            self.reading.discard(token)
            if self.lookup.get(key) is chat and key==self.current and self.rows and self.rows[-1]['id']==last:
                chat['unread']=0
                self.draw_list()
        def fail(reason):
            self.reading.discard(token)
            self.status.set(reason)
        self.call('read',done,fail,peer=key,msg=last)

    def enter(self,event):
        if event.state & 1:return
        self.submit()
        return 'break'

    def writable(self):
        return self.current and not self.sending and str(self.entry['state'])!='disabled'

    def submit(self,file=None):
        if not self.writable():return
        text='' if file else self.entry.get('1.0','end-1c')
        if not file and not text.strip():return
        if len(text.encode('utf-16-le'))>8192:
            self.status.set('Текст длиннее 4096 символов.')
            return
        reply=self.replies.get(self.current,{}).get('id')
        def finish(m):
            if reply is not None:
                m['reply']=reply
                self.replies.pop(self.current,None)
            self.sending=False
            self.seq+=1
            if not file:
                self.entry.config(state='normal')
                self.entry.delete('1.0','end')
                self.entry.edit_reset()
            if self.demo or not any(r['id']==m['id'] for r in self.rows):self.rows.append(m)
            row=self.lookup.get(self.current)
            if row:
                row.update(preview=m['text'] or m.get('file',''),time=m['time'])
            self.draw_list()
            self.controls()
            self.modified()
            self.render()
            self.entry.focus_set()
        if self.demo:
            self.local_id+=1
            m=dict(id=self.local_id,name='Вы',out=True,text=text,time=dt.datetime.now().strftime('%H:%M'),day='Локальные сообщения')
            if file:
                raw=base64.b64decode(file['data'])
                try:
                    converted=file.get('converted')
                    self.thumbs[(self.current,self.local_id)]=tk_image(converted or raw,(204,124))
                    if converted:self.converted[self.local_id]=converted
                except Problem as ex:
                    self.status.set(str(ex))
                    return
                except Exception:
                    self.status.set('Ошибка чтения фотографии.')
                    return
                self.local[self.local_id]=raw
                m.update(image=True,download=True,file=file['name'])
                while len(self.local)>24 or len(self.local)>1 and sum(map(len,self.local.values()))+sum(map(len,self.converted.values()))>48*1024*1024:
                    old=self.local.popitem(last=False)[0]
                    self.thumbs.pop((self.current,old),None)
                    self.converted.pop(old,None)
                    for item in self.rows:
                        if item.get('id')==old:item.update(image=False,download=False,file='Изображение выгружено из памяти')
            finish(m)
            return
        self.sending=True
        self.controls()
        def fail(reason):
            self.sending=False
            self.controls()
            self.status.set(reason)
        self.call('send',lambda r:finish(r['message']),fail,peer=self.current,text=text,file=file,reply=reply)

    def upload(self,photo=False):
        if not self.writable():return
        target=self.current
        types=[('Изображения','*.jpg *.jpeg *.png *.gif *.bmp *.webp'),('Все файлы','*.*')]
        path=filedialog.askopenfilename(parent=self.root,title='Выберите фото' if photo else 'Выберите файл',
                                        filetypes=types if photo or self.demo else [('Все файлы','*.*')])
        if not path or target!=self.current:return
        p=Path(path)
        try:
            if not 0<p.stat().st_size<=LIMIT:raise Problem('Поддерживаются файлы от 1 байта до 8 МБ.')
            raw=p.read_bytes()
            converted=None
            if self.demo and sys.platform=='win32' and Image is None and raw.startswith((b'\xff\xd8',b'BM')):
                converted=windows_local_png(p)
            as_photo=False
            if (photo or self.demo) and Image is not None:
                decode(raw)
                as_photo=raw.startswith((b'\xff\xd8',b'\x89PNG')) and p.suffix.lower() in ('.jpg','.jpeg','.png')
            if not self.demo:
                mode='как фото' if as_photo else 'как файл без сжатия'
                if not messagebox.askyesno('Подтверждение','Отправить «%s» %s в чат «%s»?'%(p.name,mode,self.lookup[target]['name'])):return
            if target==self.current:
                self.submit(dict(name=p.name,data=base64.b64encode(raw).decode(),as_photo=as_photo,converted=converted))
        except OSError:self.status.set('Не удалось прочитать файл.')
        except Problem as e:self.status.set(str(e))

    def call(self,action,done,fail=None,**args):
        future=asyncio.run_coroutine_threadsafe(self.client.dispatch(dict(action=action,**args)),self.loop)
        gen=self.generation
        def check():
            if self.closing or gen!=self.generation:
                return
            if not future.done():
                self.root.after(55,check)
                return
            try:
                result=future.result()
            except Exception as exc:
                (fail or self.status.set)(describe(exc))
                return
            done(result)
        check()

    def account(self):
        if not self.demo:
            if not self.sending and messagebox.askyesno('Telegram','Завершить этот сеанс Telegram?'):
                self.call('logout',lambda _:self.reset(True))
            return
        if not all(importlib.util.find_spec(x) for x in ('telethon','qrcode')):
            messagebox.showinfo('Деморежим','Запустите Start.cmd для установки библиотек Telegram.')
            return
        if self.login_box:return
        if PROFILE.is_file() and messagebox.askyesno('Telegram','Использовать сохранённый вход Windows?'):
            args=dict(resume=True)
        else:
            num=simpledialog.askstring('Telegram','API ID приложения с my.telegram.org/apps')
            if not num:return
            key=simpledialog.askstring('Telegram','API Hash приложения',show='*')
            if not key:return
            args=dict(appId=num.strip(),hash=key.strip(),remember=messagebox.askyesno(
                'Вход','Сохранить вход в этом профиле Windows?'))
        box=self.login_box=tk.Toplevel(self.root)
        box.transient(self.root)
        box.grab_set()
        box.title('Telegram • Подключение устройства')
        hint=ttk.Label(box,text='Подключение…',padding=12)
        hint.pack()
        qr=tk.Label(box,background='white')
        qr.pack()
        def hide():
            self.login_box=None
            box.destroy()
        def fail(reason):
            hide()
            messagebox.showerror('Вход',reason)
        def cancel():
            hide()
            self.call('cancel',lambda _:None)
        box.protocol('WM_DELETE_WINDOW',cancel)
        ttk.Button(box,text='Отмена',command=cancel).pack(pady=10)
        previous=[None]
        def watch():
            if self.login_box is not box:return
            self.call('state',update,fail)
        def update(r):
            if self.login_box is not box:return
            state=r['state']
            if state=='error':return fail(r['reason'])
            if state=='ready':
                hide()
                self.reset(False)
                if r.get('warning'):messagebox.showwarning('Сеанс',r['warning'])
                return
            if state=='password':
                qr.config(image='')
                password=simpledialog.askstring('Telegram','Облачный пароль',parent=box,show='*')
                if not password:return cancel()
                def retry(reason):
                    messagebox.showerror('Вход',reason,parent=box)
                    watch()
                self.call('password',lambda _:watch(),retry,password=password)
                return
            if state=='qr' and r['qr']!=previous[0]:
                matrix=previous[0]=r['qr']
                hint.config(text='Telegram на телефоне → Настройки → Устройства → Подключить устройство')
                n=len(matrix)
                pic=tk.PhotoImage(width=n,height=n)
                pic.put(' '.join('{'+ ' '.join('#000000' if v else '#ffffff' for v in row)+'}' for row in matrix))
                qr.pic=pic.zoom(max(2,300//n))
                qr.config(image=qr.pic)
            self.root.after(800,watch)
        self.call('login',lambda _:watch(),fail,**args)

    def quit(self):
        if self.closing:return
        if self.sending and not messagebox.askyesno('Выход','Отправка ещё идёт. Закрыть программу?'):return
        self.closing=True
        self.root.withdraw()
        future=asyncio.run_coroutine_threadsafe(self.client.close(),self.loop)
        def wait(count=0):
            if not future.done() and count<100:
                self.root.after(100,lambda:wait(count+1))
                return
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.root.destroy()
        wait()


def launch():
    logging.disable(logging.CRITICAL)
    main=tk.Tk()
    if 'vista' in ttk.Style().theme_names():ttk.Style().theme_use('vista')
    errors=[]
    if SMOKE:
        print('Tk started')
        def record(kind,value,tb):
            errors.append(kind)
            traceback.print_exception(kind,value,tb)
        main.report_callback_exception=record
    app = Desktop(main)
    if SMOKE:
        print('Loading Telegram libraries')
        import telethon, qrcode
        print('Drawing demo')
        main.update()
        app.layout()
        main.update()
        if not (app.demo and app.thumbs and app.body.targets and Image is not None):
            raise RuntimeError('Incomplete startup')
        app.open_photo(app.rows[-1])
        main.update()
        if not app.viewers[-1].winfo_exists():
            raise RuntimeError('Photo viewer failed')
        app.viewers[-1].destroy()
        main.after(200, app.quit)
    main.mainloop()
    if SMOKE:
        if errors:
            raise RuntimeError('Tk callback failed')
        faulthandler.cancel_dump_traceback_later()
        print('AeroTalk smoke test passed')


if __name__=='__main__':
    if SMOKE:
        try:
            launch()
        except BaseException:
            traceback.print_exc()
            log.flush()
            os._exit(1)
    else:
        launch()
