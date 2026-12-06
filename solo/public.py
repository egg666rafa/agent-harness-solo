"""Public network tools; each proxy CONNECT uses a validated literal IP."""
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import socket
import ssl
import time
from urllib.parse import urljoin,urlsplit,urlunsplit

from .sandbox import ToolError

PROXY=('127.0.0.1',7897)
MAX_BODY=256*1024
REDIRECTS={301,302,303,307,308}
EXA='https://mcp.exa.ai/mcp'


def public_url(value):
    if not isinstance(value,str) or len(value)>3000 or any(ord(c)<33 for c in value) or '\\' in value:
        raise ToolError('仅接受公开 HTTP(S) 链接')
    try:
        url=urlsplit(value)
        host=(url.hostname or '').encode('idna').decode('ascii').lower().rstrip('.')
        port=443 if url.scheme=='https' else 80
        if (url.scheme not in ('http','https') or not host or url.username is not None or url.password is not None
                or url.port not in (None,port) or '%' in host or host=='localhost' or host.endswith(('.localhost','.local','.internal'))):
            raise ValueError()
        addresses=socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)
        ips=set(ipaddress.ip_address(row[4][0]) for row in addresses)
        if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved or
                          (ip.version==6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or
                          any(ip in network for network in (ipaddress.ip_network('64:ff9b::/96'),ipaddress.ip_network('64:ff9b:1::/48'))))) for ip in ips):
            raise ValueError()
    except (UnicodeError,ValueError,OSError):
        raise ToolError('链接不公开、解析失败或命中 SSRF 拦截') from None
    return url,host,port,str(sorted(ips,key=lambda ip:(ip.version,int(ip)))[0])


def proxy_request(value, method='GET', body=None, headers=None, *, deadline=None):
    deadline=deadline or time.monotonic()+20
    url,host,port,ip=public_url(value)
    address=f'[{ip}]' if ':' in ip else ip
    host_header=f'[{host}]' if ':' in host else host
    def left():
        seconds=deadline-time.monotonic()
        if seconds<=0: raise TimeoutError()
        return min(seconds,8)
    h=http.client.HTTPConnection(*PROXY,timeout=left())
    h.set_tunnel(address,port)
    try:
        h.connect()
        h.sock.settimeout(left())
        if url.scheme=='https':
            h.sock=ssl.create_default_context().wrap_socket(h.sock,server_hostname=host)
        request_headers={'Host':host_header,'Accept-Encoding':'identity','User-Agent':'AgentHarnessSolo/1.0'}
        request_headers.update(headers or {})
        target=urlunsplit(('', '',url.path or '/',url.query,''))
        h.request(method,target,body=body,headers=request_headers)
        h.sock.settimeout(left())
        sock=h.sock
        with h.getresponse() as response:
            if response.getheader('Content-Encoding','identity').lower() not in ('','identity'):
                raise ToolError('公网响应编码不受支持')
            data=bytearray()
            while response.status not in REDIRECTS:
                timeout=left()
                if sock: sock.settimeout(timeout)
                part=response.read1(min(8192,MAX_BODY+1-len(data)))
                if not part: break
                data.extend(part)
                if len(data)>MAX_BODY: raise ToolError('公网响应超过 256 KiB')
            return response.status, {k.lower():v for k,v in response.getheaders()},bytes(data)
    except (OSError,http.client.HTTPException,UnicodeError):
        raise ToolError('公网连接失败：代理、TLS 或目标站点不可达') from None
    finally:
        h.close()


class Text(HTMLParser):
    def __init__(self):
        super().__init__();self.parts=[];self.hidden=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','noscript'): self.hidden+=1
        if not self.hidden and tag in ('p','br','li','h1','h2','h3','div','tr'): self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style','noscript'): self.hidden=max(0,self.hidden-1)
    def handle_data(self,data):
        if not self.hidden: self.parts.append(data)


def fetch(url):
    deadline=time.monotonic()+20
    for _ in range(6):
        status,headers,body=proxy_request(url,deadline=deadline)
        if status in REDIRECTS and headers.get('location'):
            url=urljoin(url,headers['location']);continue
        if not 200<=status<300: raise ToolError(f'公网来源返回 HTTP {status}')
        media=headers.get('content-type','').split(';')[0].lower()
        if media not in ('text/plain','text/html','application/xhtml+xml','application/json','text/markdown'):
            raise ToolError('仅获取网页、纯文本、Markdown 或 JSON')
        text=body.decode('utf-8','replace')
        if media in ('text/html','application/xhtml+xml'):
            page=Text();page.feed(text);text=''.join(page.parts)
        return {'url':url,'text':text.strip()}
    raise ToolError('公网链接重定向过多')


def rpc_json(body,ctype,ident):
    if 'text/event-stream' in ctype:
        records=[]
        for block in body.decode('utf-8').replace('\r\n','\n').split('\n\n'):
            lines=[line[5:].lstrip() for line in block.split('\n') if line.startswith('data:')]
            if lines: records.append(json.loads('\n'.join(lines)))
    else:
        records=[json.loads(body)]
    return next(r['result'] for r in records if r.get('id')==ident and 'result' in r)


def search(query,limit):
    if any(ord(c)<32 for c in query) or any(marker in query.casefold() for marker in
                                            ('api_key','api-key','bearer ','sk-','relay_','-----begin')):
        raise ToolError('只允许公开搜索词，不发送凭据标记')
    deadline=time.monotonic()+20
    headers={'Accept':'application/json, text/event-stream','Content-Type':'application/json','MCP-Protocol-Version':'2025-03-26'}
    def rpc(method,params,ident=None):
        data=dict(jsonrpc='2.0',method=method,params=params)
        if ident is not None: data['id']=ident
        code,reply,body=proxy_request(EXA,'POST',json.dumps(data).encode(),headers,deadline=deadline)
        if code not in (200,202,204): raise ToolError(f'公网搜索返回 HTTP {code}，未切换服务')
        if session:=reply.get('mcp-session-id'):
            if not 1<=len(session)<=256 or any(ord(c)<33 or ord(c)>126 for c in session):
                raise ToolError('公网搜索返回无效会话标识')
            headers['Mcp-Session-Id']=session
        return None if ident is None else rpc_json(body,reply.get('content-type',''),ident)
    try:
        init=rpc('initialize',dict(protocolVersion='2025-03-26',capabilities={},
                                 clientInfo=dict(name='AgentHarnessSolo',version='1.0')),1)
        if init.get('protocolVersion')!='2025-03-26': raise ValueError()
        rpc('notifications/initialized',{})
        output=rpc('tools/call',dict(name='web_search_exa',arguments=dict(query=query,numResults=limit)),2)
        if output.get('isError'): raise ValueError()
        return {'source':'Exa','results':[x['text'] for x in output['content'] if x.get('type')=='text']}
    except (AttributeError,KeyError,TypeError,ValueError,StopIteration):
        raise ToolError('公网搜索回执无效，未得到可用结果') from None
    finally:
        if 'Mcp-Session-Id' in headers:
            try: proxy_request(EXA,'DELETE',headers=headers,deadline=min(deadline,time.monotonic()+1))
            except ToolError: pass
