"""Exact loopback host/origin checks for legacy servers inside the CLI worker."""
from http.server import BaseHTTPRequestHandler


def install(port):
    if type(port) is not int or not 1<=port<=65535:raise ValueError('HOST_GUARD_UNAVAILABLE')
    original=BaseHTTPRequestHandler.parse_request
    host=f'127.0.0.1:{port}'
    origin='http://'+host
    def parse(handler):
        if not original(handler):return False
        hosts=handler.headers.get_all('Host',[])
        origins=handler.headers.get_all('Origin',[])
        sites=handler.headers.get_all('Sec-Fetch-Site',[])
        lengths=handler.headers.get_all('Content-Length',[])
        length_ok=(not lengths or (len(lengths)==1 and lengths[0].isascii() and lengths[0].isdigit()
                                  and len(lengths[0])<=7 and int(lengths[0])<=1048576))
        state_get=handler.path=='/rematch' or handler.path.startswith('/test/')
        if (hosts!=[host] or len(origins)>1 or any(value!=origin for value in origins)
                or len(sites)>1 or any(value not in ('same-origin','none') for value in sites)
                or not length_ok or handler.headers.get_all('Transfer-Encoding',[]) or len(handler.path)>8192
                or (state_get and origins!=[origin] and sites!=['same-origin'])
                or (handler.command not in ('GET','HEAD','OPTIONS') and origins!=[origin])):
            handler.send_error(403,'REQUEST_ORIGIN_REJECTED')
            return False
        return True
    BaseHTTPRequestHandler.parse_request=parse
