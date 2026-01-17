# -*- coding: utf-8 -*-

import wx
import imaplib
import socket
import urllib.request
import urllib.error
import json
import threading
import logging

from time import sleep
from wx.lib.newevent import NewEvent

StatusChangedEvent, EVT_STATUS_CHANGED = NewEvent()


class Mode(object):
    def __init__(self):
        self._evt_transport = wx.Frame(wx.GetApp().GetTopWindow())

    def bind(self, evt, handler):
        self._evt_transport.Bind(evt, handler)

    def unbind(self, evt, handler):
        self._evt_transport.Unbind(evt, handler=handler)

    def _post_event(self, event):
        if isinstance(self._evt_transport, wx.EvtHandler):
            wx.PostEvent(self._evt_transport, event)


class ImapMode(Mode):
    def __init__(self, device, interval=20):
        super(ImapMode, self).__init__()
        self.device = device
        self.interval = interval
        self.status = u''
        self._prev_count = 0
        self._host = None
        self._port = None
        self._login = None
        self._password = None

    def set_host_port(self, host, port):
        self._host = host
        self._port = port

    def set_credentials(self, login, password):
        self._login = login
        self._password = password

    def loop(self):
        self._stopped = False
        while not self._stopped:
            self.set_status(u"Проверка почты…")
            count = 0

            try:
                count = self._fetch_unread_count()
                message = u"Писем: {}".format(count)
            except imaplib.IMAP4.error as e:
                message = u"Неверные логин/пароль"
            except socket.error:
                message = u"Нет соединения с сервером"

            self.set_status(message)

            if self._stopped:
                break

            if count > self._prev_count:
                self.device.blink()

            if count:
                self.device.go_green()
            else:
                self.device.go_red()

            self._prev_count = count

            countdown = self.interval
            while countdown > 0 and not self._stopped:
                sleep(0.1)
                countdown -= 0.1
                self.set_status(u"{} ~ {:.0f}".format(message, countdown))

    def stop(self):
        self._stopped = True

    def set_status(self, status):
        self.status = status
        self._post_event(StatusChangedEvent(status=status))

    def _fetch_unread_count(self):
        connection = imaplib.IMAP4_SSL(self._host, self._port)
        connection.login(self._login, self._password)
        connection.select()
        resp = connection.search(None, 'UnSeen')
        return len(resp[1][0].split()) if resp[1][0] else 0


class GMailMode(ImapMode):
    def __init__(self, device, interval=20):
        super(GMailMode, self).__init__(device, interval)
        self.set_host_port('imap.gmail.com', 993)


class MailruMode(ImapMode):
    def __init__(self, device, interval=20):
        super(MailruMode, self).__init__(device, interval)
        self.set_host_port('imap.mail.ru', 993)


class SlackMode(ImapMode):
    def __init__(self, device, interval=10):
        self.UNREADS = []
        self._init_logging()
        super(SlackMode, self).__init__(device, interval)

    def _init_logging(self):
        logger = logging.getLogger(SlackMode.__name__)
        logger.setLevel(logging.INFO)
        console_handler = logging.StreamHandler()
        formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        self._logger = logger

    def decorate(func):
        base_url = 'https://slack.com/api/'

        def wrapper(self, uri_part):
            uri_part = func(self, uri_part)
            token = self._login
            return '{}{}?token={}'.format(base_url, uri_part, token)
        return wrapper

    @decorate
    def get_url(self, uri_part):
        return uri_part

    def get_unreads_count(self, item_id, uri_part):
        history_url = self.get_url('{}.history'.format(uri_part))
        url = '{}&channel={}&unreads=True'.format(history_url, item_id)
        try:
            with urllib.request.urlopen(url) as response:
                data = response.read().decode('utf-8')
                history = json.loads(data)
            unread_display = history.get('unread_count_display', 0)
            self.UNREADS.append(int(unread_display))
        except urllib.error.URLError as e:
            self.error(e)

    def get_unreads(self, uri, key):
        url = self.get_url(uri)
        try:
            with urllib.request.urlopen(url) as response:
                data = response.read().decode('utf-8')
                resp = json.loads(data)
        except urllib.error.URLError as e:
            self.error(e)
            return

        if 'error' in resp:
            self.error(str(resp['error']))
            return

        items = resp.get(key, [])
        ids = [x['id'] for x in items]
        threads = []
        for item_id in ids:
            uri_part = uri.split('.')[0]
            t = threading.Thread(target=self.get_unreads_count, args=(item_id, uri_part))
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

    def error(self, message):
        self._logger.error('Ошибка: %s', message)
        self.set_status(str(message))
        self.stop()
        raise LoginError

    def _fetch_unread_count(self):
        self.UNREADS = []
        if not self._login:
            message = 'Отсутствует токен.'
            self.error(message)

        self._fetch_threads()
        res = sum(self.UNREADS)
        if res:
            self._logger.info('Новых писем: %s', res)
        return res

    def _fetch_threads(self):
        self.get_unreads('channels.list', 'channels')
        self.get_unreads('im.list', 'ims')


class LoginError(Exception):
    pass