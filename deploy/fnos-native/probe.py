"""fnOS readiness: the owned socket must serve the expected HTTP denial."""
import socket
import struct
import sys


def ready(path, pid):
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(0.5)
            sock.connect(path)
            if sys.platform == 'linux':
                peer = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
                if struct.unpack('3i', peer)[0] != pid:
                    return False
            sock.sendall(b'GET / HTTP/1.0\r\nHost: localhost\r\n\r\n')
            with sock.makefile('rb') as response:
                return response.readline(128).split()[0:2] == [b'HTTP/1.1', b'403']
    except OSError:
        return False


if __name__ == '__main__':
    sys.exit(0 if ready(sys.argv[1], int(sys.argv[2])) else 1)
