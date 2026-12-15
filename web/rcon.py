import os
import re
import socket
import struct
import threading
import time


SERVERDATA_AUTH = 3
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_RESPONSE_VALUE = 0


class RCONError(Exception):
    pass


class RCON:
    """Клиент Source RCON (TCP) для srcds / Counter-Strike: Source."""

    def __init__(self, host: str, port, password: str = '', timeout: float = 2.0):
        self.host = host
        self.port = int(port)
        self.password = password or ''
        self.timeout = timeout
        self._lock = threading.Lock()

    # ---- низкоуровневый протокол ----
    @staticmethod
    def _send_packet(sock, packet_id: int, packet_type: int, body: str):
        payload = (
            struct.pack('<ii', packet_id, packet_type)
            + body.encode('utf-8', 'ignore')
            + b'\x00\x00'
        )
        sock.sendall(struct.pack('<i', len(payload)) + payload)

    @staticmethod
    def _recv_exact(sock, size: int) -> bytes:
        buf = b''
        while len(buf) < size:
            chunk = sock.recv(size - len(buf))
            if not chunk:
                raise RCONError('соединение закрыто сервером')
            buf += chunk
        return buf

    def _recv_packet(self, sock):
        raw_size = self._recv_exact(sock, 4)
        (size,) = struct.unpack('<i', raw_size)
        if size < 10 or size > 1024 * 1024:
            raise RCONError('некорректный пакет RCON')
        data = self._recv_exact(sock, size)
        packet_id, packet_type = struct.unpack('<ii', data[:8])
        body = data[8:-2].decode('utf-8', 'ignore').replace('\x00', '')
        return packet_id, packet_type, body

    def _open(self):
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        self._send_packet(sock, 1, SERVERDATA_AUTH, self.password)

        while True:
            packet_id, packet_type, _body = self._recv_packet(sock)
            if packet_type == SERVERDATA_AUTH_RESPONSE:
                if packet_id == -1:
                    raise RCONError('неверный RCON пароль')
                return sock
            # некоторые srcds присылают пустой RESPONSE_VALUE перед ответом авторизации

    def _execute(self, sock, commands):
        """Отправить команды и дождаться вывода (маркер + idle-таймаут)."""
        for i, command in enumerate(commands, start=2):
            self._send_packet(sock, i, SERVERDATA_EXECCOMMAND, command)

        marker = '__RCON_END_%s__' % os.urandom(4).hex()
        self._send_packet(sock, 9000, SERVERDATA_EXECCOMMAND, 'echo ' + marker)

        chunks = []
        text = ''
        deadline = time.time() + self.timeout
        sock.settimeout(0.3)
        while time.time() < deadline:
            try:
                _packet_id, packet_type, body = self._recv_packet(sock)
            except socket.timeout:
                break
            if packet_type == SERVERDATA_RESPONSE_VALUE and body:
                chunks.append(body)
                text = ''.join(chunks)
                if marker in text:
                    break

        return text.replace(marker, '').strip()

    @staticmethod
    def _prepare(text: str) -> str:
        text = text.strip()
        low = text.lower()
        if 'bad rcon_password' in low or 'bad password' in low:
            return 'Ошибка: неверный RCON пароль'
        return text

    # ---- публичное API ----
    def send(self, command: str) -> str:
        with self._lock:
            sock = None
            try:
                sock = self._open()
                return self._prepare(self._execute(sock, [command]))
            except RCONError as e:
                return f'Ошибка RCON: {e}'
            except socket.timeout:
                return 'Ошибка: таймаут RCON (сервер не отвечает)'
            except OSError as e:
                return f'Ошибка RCON: {e}'
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def send_combined(self, commands) -> str:
        """Выполнить несколько команд в одной авторизованной сессии."""
        commands = list(commands)
        if not commands:
            return ''
        with self._lock:
            sock = None
            try:
                sock = self._open()
                return self._prepare(self._execute(sock, commands))
            except RCONError as e:
                return f'Ошибка RCON: {e}'
            except socket.timeout:
                return 'Ошибка: таймаут RCON (сервер не отвечает)'
            except OSError as e:
                return f'Ошибка RCON: {e}'
            finally:
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    def send_many(self, commands):
        """Совместимость: вернуть список результатов (вывод объединён)."""
        commands = list(commands)
        output = self.send_combined(commands)
        results = [output] + [''] * (len(commands) - 1)
        return results[:len(commands)]
