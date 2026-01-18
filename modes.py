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

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)

StatusChangedEvent, EVT_STATUS_CHANGED = NewEvent()

class Mode(object):
    def __init__(self):
        self._evt_transport = wx.Frame(wx.GetApp().GetTopWindow())
        self.logger = logging.getLogger(self.__class__.__name__)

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
        self.logger.info("Установлен IMAP-сервер: %s:%d", host, port)

    def set_credentials(self, login, password):
        if not login or not password:
            raise ValueError("Логин и пароль не могут быть пустыми")
        self._login = str(login).strip()
        self._password = str(password)
        self.logger.info("Учётные данные установлены для пользователя: %s", self._login)

    def loop(self):
        self._stopped = False
        self.logger.info("Запущен цикл опроса IMAP")
        while not self._stopped:
            self.set_status(u"Проверка почты…")
            count = 0

            try:
                count = self._fetch_unread_count()
                message = u"Писем: {}".format(count)
                self.logger.info("Успешно получено количество непрочитанных: %d", count)
            except imaplib.IMAP4.error as e:
                message = u"Неверные логин/пароль"
                self.logger.error("Ошибка авторизации IMAP: %s", str(e))
            except socket.error as e:
                message = u"Нет соединения с сервером"
                self.logger.error("Ошибка сети при подключении к IMAP: %s", str(e))
            except Exception as e:
                message = u"Неизвестная ошибка"
                self.logger.exception("Необработанное исключение в _fetch_unread_count")

            self.set_status(message)

            if self._stopped:
                break

            if count > self._prev_count:
                self.logger.info("Обнаружены новые письма → запуск мигания")
                self.device.blink()

            if count:
                self.logger.debug("Есть письма → включаем зелёный")
                self.device.go_green()
            else:
                self.logger.debug("Нет писем → включаем красный")
                self.device.go_red()

            self._prev_count = count

            countdown = self.interval
            while countdown > 0 and not self._stopped:
                sleep(0.1)
                countdown -= 0.1
                self.set_status(u"{} ~ {:.0f}".format(message, countdown))

        self.logger.info("Цикл опроса IMAP остановлен")

    def stop(self):
        self._stopped = True
        self.logger.info("Получена команда остановки режима")

    def set_status(self, status):
        self.status = status
        self._post_event(StatusChangedEvent(status=status))

    def _fetch_unread_count(self):
        self.logger.debug("Подключение к %s:%d", self._host, self._port)
        connection = imaplib.IMAP4_SSL(self._host, self._port)
        connection.login(self._login, self._password)
        connection.select()
        resp = connection.search(None, 'UnSeen')
        unread_count = len(resp[1][0].split()) if resp[1][0] else 0
        connection.logout()
        return unread_count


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
        super(SlackMode, self).__init__(device, interval)

    def get_url(self, uri_part):
        base_url = 'https://slack.com/api/'
        token = self._login
        return f"{base_url}{uri_part}?token={token}"

    def get_unreads_count(self, item_id, uri_part):
        history_url = self.get_url(f'{uri_part}.history')
        url = f"{history_url}&channel={item_id}&unreads=True"
        try:
            with urllib.request.urlopen(url) as response:
                data = response.read().decode('utf-8')
                history = json.loads(data)
            unread_display = history.get('unread_count_display', 0)
            self.UNREADS.append(int(unread_display))
            self.logger.debug("Канал %s: непрочитанных = %d", item_id, unread_display)
        except urllib.error.URLError as e:
            self.logger.error("Ошибка при запросе истории канала %s: %s", item_id, e)
            raise

    def get_unreads(self, uri, key):
        url = self.get_url(uri)
        try:
            with urllib.request.urlopen(url) as response:
                data = response.read().decode('utf-8')
                resp = json.loads(data)
        except urllib.error.URLError as e:
            self.logger.error("Ошибка при запросе %s: %s", uri, e)
            raise

        if 'error' in resp:
            err_msg = resp['error']
            self.logger.error("Slack API вернул ошибку: %s", err_msg)
            raise LoginError(err_msg)

        items = resp.get(key, [])
        ids = [x['id'] for x in items]
        self.logger.info("Найдено %d каналов/ЛС для проверки", len(ids))

        threads = []
        for item_id in ids:
            uri_part = uri.split('.')[0]
            t = threading.Thread(target=self.get_unreads_count, args=(item_id, uri_part))
            threads.append(t)
            t.start()

        for t in threads:
            t.join()

    def _fetch_unread_count(self):
        self.UNREADS = []
        if not self._login:
            msg = "Отсутствует токен Slack"
            self.logger.error(msg)
            raise LoginError(msg)

        self.logger.info("Начинаю опрос Slack API")
        self._fetch_threads()
        total = sum(self.UNREADS)
        self.logger.info("Итого непрочитанных в Slack: %d", total)
        return total

    def _fetch_threads(self):
        self.get_unreads('channels.list', 'channels')
        self.get_unreads('im.list', 'ims')


class LoginError(Exception):
    pass