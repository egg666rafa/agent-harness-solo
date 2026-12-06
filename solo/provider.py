"""The sole inference route; local protocol doubles implement the same interface."""
from http.client import IncompleteRead
import json
import socket
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler

from .sandbox import Stopped

MODEL='gpt-6.2-sol'
GATEWAY='https://example.invalid/v1'
RELAY_PROXY='http://127.0.0.1:7897'
USER_AGENT='AgentHarnessSolo/1.0'
TRANSIENT_HTTP=frozenset({408,429,500,502,503,504})
TRANSIENT_PROVIDER=frozenset({'server_error','rate_limit_exceeded','overloaded'})


class ModelError(Exception):
    def __init__(self,message,usage=None,*,code='provider_error'):
        super().__init__(message);self.usage=usage;self.code=code


def transport_error(exc):
    cause=exc.reason if isinstance(exc,URLError) else exc
    if isinstance(cause,TimeoutError):return 'network_timeout'
    if isinstance(cause,(ConnectionError,socket.gaierror,IncompleteRead)):return 'network_unavailable'
    return 'provider_error'  # Includes TLS failures and proxy CONNECT denials.


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*_args,**_kwargs): return None


def reported(data):
    usage=data.get('usage') or {}
    pair=(usage.get('input_tokens'),usage.get('output_tokens')) if isinstance(usage,dict) else (None,None)
    return pair if all(type(n) is int and n>=0 for n in pair) and sum(pair)>0 else None


class Responses:
    def __init__(self, config):
        try:
            profile=json.loads(Path(config).read_text(encoding='utf-8-sig'))['profiles']['relay']
            if (profile['base_url'].rstrip('/'),profile['model'],profile['reasoning_protocol'],profile['reasoning_effort'])!=(GATEWAY,MODEL,'responses','high'):
                raise ValueError()
            self.key=profile['api_key']
            if not isinstance(self.key,str) or not self.key or any(ord(c)<33 for c in self.key): raise ValueError()
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            raise SystemExit('私有配置缺失或不匹配固定 Responses 路由；未启动。') from None
        # Match the verified local relay route without inheriting browser/system proxy settings.
        self.opener=build_opener(ProxyHandler({'https':RELAY_PROXY}),NoRedirect())
        self.opener.addheaders=[('User-Agent',USER_AGENT)]

    def answer(self,messages,tools,max_tokens,stop,on_text=None):
        if stop.is_set(): raise Stopped()
        body=dict(model=MODEL,input=messages,max_output_tokens=max_tokens,reasoning={'effort':'high'},
                  include=['reasoning.encrypted_content'],store=False,stream=True)
        if tools: body.update(tools=tools,parallel_tool_calls=False)
        request=Request(GATEWAY+'/responses',json.dumps(body,ensure_ascii=False).encode(),headers={
             'Authorization':'Bearer '+self.key,'Content-Type':'application/json','Accept':'text/event-stream'})
        data=None; usage=None
        try:
            with self.opener.open(request,timeout=12) as response:
                ctype=response.headers.get('Content-Type','')
                if 'application/json' in ctype:
                    raw=response.read(2*1024*1024+1)
                    if len(raw)>2*1024*1024:raise ValueError()
                    data=json.loads(raw);usage=reported(data)
                elif 'text/event-stream' in ctype:
                    pending=[]; deadline=time.monotonic()+100; total=0
                    while True:
                        if stop.is_set(): raise Stopped()
                        if time.monotonic()>deadline: raise TimeoutError()
                        line=response.readline(512*1024+1)
                        if not line:raise ModelError('模型响应流提前断开',code='network_unavailable')
                        total+=len(line)
                        if len(line)>512*1024 or total>4*1024*1024: raise ValueError()
                        if line.startswith(b'data:'): pending.append(line[5:].strip())
                        elif not line.strip() and pending:
                            event_raw=b'\n'.join(pending);pending=[]
                            if event_raw==b'[DONE]': break
                            event=json.loads(event_raw)
                            if on_text and event.get('type')=='response.output_text.delta' and isinstance(event.get('delta'),str):
                                on_text(event['delta'])
                            if event.get('type') in ('response.completed','response.incomplete','response.failed'):
                                data=event['response'];usage=reported(data);break
                            if event.get('type')=='error':
                                code='provider_transient' if event.get('code') in TRANSIENT_PROVIDER else 'provider_error'
                                raise ModelError('模型通道返回请求错误',code=code)
        except HTTPError as exc:
            status=exc.code;exc.close()
            if status in (401,403):code='provider_access_denied'
            elif status in (408,504):code='network_timeout'
            elif status in TRANSIENT_HTTP:code='provider_transient'
            else:code='provider_error'
            raise ModelError(f'模型通道返回 HTTP {status}',code=code) from None
        except (URLError,OSError,IncompleteRead) as exc:
            raise ModelError('模型通道网络连接中断、超时或不可用',usage,code=transport_error(exc)) from None
        except (ValueError,TypeError,KeyError,AttributeError):
            raise ModelError('模型通道返回无效协议响应',usage,code='provider_protocol_error') from None
        reasoning=(data.get('reasoning') or {}) if isinstance(data,dict) else None
        if not isinstance(reasoning,dict) or data.get('model')!=MODEL or reasoning.get('effort','high')!='high':
            raise ModelError('模型通道未确认固定模型或推理档位',usage,code='provider_protocol_error')
        if data.get('status')!='completed':
            why=data.get('incomplete_details');error=data.get('error')
            if isinstance(why,dict) and why.get('reason')=='max_output_tokens':
                raise ModelError('达到本次模型请求的输出额度',usage,code='budget_stopped')
            code='provider_transient' if isinstance(error,dict) and isinstance(error.get('code'),str) and error['code'] in TRANSIENT_PROVIDER else 'provider_error'
            raise ModelError('模型未完成请求',usage,code=code)
        return data.get('output'),usage
