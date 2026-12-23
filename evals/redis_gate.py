# A gate between a worker and Redis, so an eval can make Redis "fail" and come back.
#
# The worker connects to the gate, and the gate passes every byte on to the real Redis.
#   close()  cuts every connection and refuses new ones: for the worker, Redis has stopped.
#   open_but_hang_up()  accepts connections and drops them at once: Redis is starting up.
#   open()   lets connections in again, on the same address: Redis is back.
#
# The real Redis keeps running, because other things may use it (the developer's own
# jobs, or CI's Redis container, which an eval cannot stop).

import socket
import threading
from urllib.parse import urlsplit, urlunsplit


class RedisGate:
    def __init__(self, real_url: str):
        address = urlsplit(real_url)
        self.real_address = (address.hostname, address.port or 6379)
        # The connections that are open now, both sides of each.
        self.connections = []
        self.lock = threading.Lock()
        self.listener = None
        self.hang_up = False
        # Port 0: the computer picks a free port. Later opens use the same one.
        self.port = 0
        self.open()
        # The same address with the gate's host and port; a password stays in it.
        login = ""
        if "@" in address.netloc:
            login = address.netloc.rsplit("@", 1)[0] + "@"
        self.url = urlunsplit(address._replace(netloc=f"{login}127.0.0.1:{self.port}"))

    def open_but_hang_up(self) -> None:
        self.hang_up = True
        self.listen()

    def open(self) -> None:
        self.hang_up = False
        self.listen()

    def listen(self) -> None:
        listener = socket.create_server(("127.0.0.1", self.port))
        self.port = listener.getsockname()[1]
        self.listener = listener
        threading.Thread(target=self.accept_connections, args=(listener,), daemon=True).start()

    def close(self) -> None:
        if self.listener is None:
            return
        # Under the lock, so no connection can slip in between the two steps.
        with self.lock:
            end_socket(self.listener)
            self.listener = None
            for connection in self.connections:
                end_socket(connection)
            self.connections = []

    # Runs in its own thread until the gate closes.
    def accept_connections(self, listener: socket.socket) -> None:
        while True:
            try:
                from_worker, _ = listener.accept()
            except OSError:
                # The gate was closed.
                return
            if self.hang_up:
                end_socket(from_worker)
            else:
                self.connect_to_redis(listener, from_worker)

    # Join one new connection to the real Redis, with one thread for each direction.
    def connect_to_redis(self, listener: socket.socket, from_worker: socket.socket) -> None:
        try:
            to_redis = socket.create_connection(self.real_address)
        except OSError:
            end_socket(from_worker)
            return
        with self.lock:
            # The gate closed while we were connecting.
            if self.listener is not listener:
                end_socket(from_worker)
                end_socket(to_redis)
                return
            self.connections.append(from_worker)
            self.connections.append(to_redis)
        threading.Thread(target=pass_on, args=(from_worker, to_redis), daemon=True).start()
        threading.Thread(target=pass_on, args=(to_redis, from_worker), daemon=True).start()


# Send everything that arrives on one socket to the other, until one of them ends.
def pass_on(source: socket.socket, target: socket.socket) -> None:
    try:
        while True:
            data = source.recv(65536)
            if data == b"":
                break
            target.sendall(data)
    except OSError:
        # The gate was closed, or one side went away.
        pass
    end_socket(source)
    end_socket(target)


# shutdown wakes a thread that waits on this socket; close alone does not.
def end_socket(item: socket.socket) -> None:
    try:
        item.shutdown(socket.SHUT_RDWR)
    except OSError:
        # It was not connected any more.
        pass
    item.close()
