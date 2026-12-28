"""TLS-only test relay. Runs inside a disposable, internal Docker network."""
import socketserver
import ssl


class Mail(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b'220 test relay\r\n')
        while line := self.rfile.readline(8192):
            command = line.split(None,1)[0].upper()
            if command == b'EHLO':
                self.wfile.write(b'250-localhost\r\n250 AUTH PLAIN\r\n')
            elif command == b'AUTH':
                self.wfile.write(b'235 Authenticated\r\n')
            elif command == b'DATA':
                self.wfile.write(b'354 End with dot\r\n')
                while (data:=self.rfile.readline(65536)) not in (b'',b'.\r\n'):
                    pass
                if not data: return
                print('Accepted one test message',flush=True)
                self.wfile.write(b'250 Accepted\r\n')
            elif command == b'QUIT':
                self.wfile.write(b'221 Bye\r\n')
                return
            else:
                self.wfile.write(b'250 OK\r\n')


if __name__=='__main__':
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain('/tls/cert','/tls/key')
    with socketserver.TCPServer(('',465),Mail) as srv:
        srv.socket=tls.wrap_socket(srv.socket,server_side=True)
        srv.serve_forever()
