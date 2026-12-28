# AeroTalk Desktop 0.4.0

A small, unofficial Telegram client with a Russian interface inspired by desktop messengers from 2013–2014. Built with Python, Tkinter and Telethon. The chat window runs locally without a browser or a web server.

**[Download AeroTalk for Windows x64](https://github.com/KimDokja1864/AeroTalk/releases/latest/download/AeroTalk-Windows-x64.zip)** · [Release notes and checksums](https://github.com/KimDokja1864/AeroTalk/releases/latest)

Extract the entire ZIP and run **AeroTalk.exe**. No separate Python installation is needed for this download. The app starts in offline demo mode. For live chats, choose **Войти в Telegram** and follow step 3 below.

[Русская документация](README.ru.md)

![Render of the demo window with a blue toolbar, a contact list and a sunset photo in the conversation](preview.png)

*Interface render. Fonts and spacing may vary on your system.*

## How it started

I put together a Windows 7 PC from secondhand parts and gave Telegram a classic Skype icon. Then I wondered how far I could take the idea. I wanted the square avatars, glossy buttons and little green presence lights back, with my Telegram conversations behind them.

I developed this prototype with ChatGPT. The only conversation in the offline demo is a fictional retelling of how the project started. It includes a nod to my art series *Workspace Workers*. There is no live AI integration.

## Run the demo from source

Download the repository ZIP, extract it and run **Open_Demo.cmd** on Windows. If Python with Tcl/Tk is already installed, you can also run `python client.py` from the project directory. Keep the three asset files next to the script.

Click the sunset to open the photo viewer. Use the mouse wheel to zoom, drag to pan, double-click to switch between fit and actual size, or press Esc to close. Type **sleepyhead** in the chat search box to find the hidden artwork.

Demo messages and photos stay on your computer. Closing the app clears the demo conversation changes.

## Connect to Telegram from source

**Experimental build.** The offline tests use a simulated Telegram connection. Live messaging and the Windows 7 build have not been verified end to end. Windows 7 and Python 3.8 no longer receive security updates. Use a supported system for private conversations.

1. For the Windows launcher, install Python 3.11 on Windows 10 or 11. The legacy Windows 7 SP1 target uses [Python 3.8.10](https://www.python.org/downloads/release/python-3810/). Include pip and Tcl/Tk.
2. Run **Start.cmd** from a writable folder. It creates a local virtual environment and installs the dependencies from PyPI. Leave the console open while the app runs.
3. Choose **Войти в Telegram** (Sign in). Enter your own [Telegram application credentials](https://core.telegram.org/api/obtaining_api_id) in the desktop app. Scan the QR code using Telegram on your phone under Settings → Devices → Link Desktop Device. Enter your two-step verification password if prompted.
4. Select a chat. Press Enter to send or Shift+Enter for a new line. Opening the latest messages may mark the chat as read.

| Russian control | English meaning |
| --- | --- |
| Недавние / Контакты | Recent chats / Contacts |
| Найти | Search loaded messages (Ctrl+F) |
| Фото | Send a JPEG or PNG as a photo |
| Отправить файл | Send an original file as a document |
| Сохранить | Save a copy |
| Отправить | Send |
| Выйти из аккаунта | Sign out |

The app loads up to 100 recent dialogs and 50 messages per history page. Attachments are limited to 8 MiB. The viewer supports images up to 24 megapixels and 16,000 pixels per side. Pillow adds JPEG, PNG, WebP, BMP and first-frame GIF support. Calls, secret chats and posting to channels are unavailable.

## Session privacy

Saving a login is optional. On Windows, the app uses DPAPI to protect saved session data in `%LOCALAPPDATA%\AeroTalk\login.bin`. Existing installations may continue using the original TeleSkype session file. Programs running under the same Windows account may still access it. Use Sign out to revoke the session, or review active sessions on your phone under Devices. Never share credentials, QR codes, session files or unredacted logs in a public issue.

## Build and test

Run **Build_Windows.cmd** and keep the entire generated `dist/AeroTalk` folder together. Alternatively, run **Build AeroTalk Desktop** manually from the GitHub Actions tab. The Windows workflow includes a graphical smoke test. A successful build on a recent Windows runner does not guarantee Windows 7 compatibility.

With dependencies installed, run the following from the repository root.

```sh
python -m unittest discover -s tests -v
python tests/window.py
```

The second command requires a graphical desktop. When reporting a bug, include the Windows version, Python version and steps to reproduce it. Please remove private information from screenshots.

Independent project. No affiliation with Telegram, Microsoft or OpenAI. No open-source license has been selected.

## Changes in 0.4.0

TeleSkype is now AeroTalk. Your existing saved login stays in place.

Right-click a message and choose **Ответить** to reply with text, a photo or a file. Esc cancels the reply. A failed send keeps the draft. The unread count is cleared after Telegram acknowledges the request while the conversation is active.

The signed-in client requests [official sponsored messages](https://core.telegram.org/api/sponsored-messages) for broadcast channels and bots. Scroll past the latest channel post to see the ad. Bot ads appear above the conversation. Results are cached for five minutes. There are no custom banners or ads in the offline demo. Use the **О рекламе** menu for sponsor details and reporting when available.

Experimental support covers plain text, available thumbnails, view and click requests, and reporting. Rich entities, custom accent colors, multi-ad scheduling and video playback are incomplete. Some destinations open externally after confirmation. Validate with Telegram's [test channel](https://t.me/SecretAdTestChannel) before distribution. Offline tests do not establish compliance or Windows compatibility.
