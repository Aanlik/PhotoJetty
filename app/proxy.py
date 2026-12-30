"""Exclusive HTTPS ingress policy. Uvicorn must keep proxy_headers=False."""
from dataclasses import dataclass
from ipaddress import ip_address, ip_network
import os
import re
from urllib.parse import urlsplit

_LOCAL = tuple(map(ip_network, ('127.0.0.0/8','10.0.0.0/8','172.16.0.0/12',
                                '192.168.0.0/16','::1/128','fc00::/7')))


def origin_host(origin, scheme):
    """Return the hostname (bracketed for IPv6) and authority of a canonical Origin."""
    parsed = urlsplit(origin)
    host = parsed.hostname or ''
    if ':' in host:
        host = '[' + str(ip_address(host)) + ']'
    elif len(host)>253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                                 for label in host.split('.')):
        raise ValueError('外部主机名无效')
    port = parsed.port
    if port == 0:
        raise ValueError('外部端口无效')
    authority = host if port in (None, {'http':80, 'https':443}[scheme]) else f'{host}:{port}'
    if origin != f'{scheme}://{authority}':
        raise ValueError(f'请指定规范的 {scheme.upper()} 来源，不含路径、凭据或默认端口')
    return host, authority


@dataclass(frozen=True)
class Ingress:
    peer: str
    origin: str
    authority: str
    dedicated: bool = False

    @classmethod
    def runtime(cls,peer,origin):
        # Compatibility with the M1 HTTPS1 compose overlay only. Explicit CLI
        # mode remains strict and cannot silently inherit the legacy policy.
        if 'PJ_PROXY_PEER' in os.environ or 'PJ_HTTPS_ORIGIN' in os.environ:
            if peer is not None or origin is not None:
                raise ValueError('不能同时使用两种反代配置')
            rule=cls.configure(os.getenv('PJ_PROXY_PEER'),os.getenv('PJ_HTTPS_ORIGIN'))
            return cls(rule.peer,rule.origin,rule.authority,True)
        return cls.configure(peer,origin)

    @classmethod
    def configure(cls, peer, origin):
        if peer is None and origin is None:
            return None
        if not peer or not origin:
            raise ValueError('反代地址和外部 HTTPS 来源必须同时指定')
        address = ip_address(peer)
        if not any(address in net for net in _LOCAL):
            raise ValueError('反代必须是单个本地地址')
        _, authority = origin_host(origin, 'https')
        return cls(str(address),origin,authority)

    def accepts(self, req):
        if not req.client or req.client.host != self.peer or req.scope['scheme'] != 'http':
            return False
        hosts=req.headers.getlist('host')
        if self.dedicated:
            # Fixed external Origin plus the dedicated loopback mapping.
            # Forwarded headers do not select scheme, host or caller.
            return len(hosts)==1 and hosts[0] in {
                self.authority,urlsplit(self.origin).hostname,'127.0.0.1:18741','127.0.0.1'}
        return hosts == [self.authority] and req.headers.getlist('x-forwarded-proto') == ['https']
