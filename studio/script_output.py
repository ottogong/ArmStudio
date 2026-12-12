"""保留 stdout / stderr 原始文本的有界传输与按批落盘。"""
import json
from threading import RLock


class OutputWriter:
    encoding="utf-8"
    limit=4096

    def __init__(self,pipe,stream,lock=None):
        self.pipe=pipe
        self.stream=stream
        self.lock=lock or RLock()
        self.pending=""
        self.last_fragment=""

    def isatty(self):
        return False

    def writable(self):
        return True

    def _send(self,end):
        self.pipe.send(("log",self.pending,self.stream,end))
        self.pending=""

    def write(self,data):
        if not isinstance(data,str):
            raise TypeError("文本输出需要 str")
        with self.lock:
            if data:
                self.last_fragment=""
            start=0
            while start<len(data):
                stop=start+self.limit-len(self.pending)
                newline=data.find("\n",start,stop+1)
                if newline>=0:
                    self.pending+=data[start:newline]
                    self._send("\n")
                    start=newline+1
                elif len(data)>stop:
                    self.pending+=data[start:stop]
                    self._send("")
                    start=stop
                else:
                    self.pending+=data[start:]
                    break
        return len(data)

    def flush(self):
        with self.lock:
            if self.pending:
                self.last_fragment=self.pending
                self._send("")


def write_batch(stream,stamp,items):
    stamp=round(stamp,8)
    rows=[json.dumps(dict(t=stamp,event="output",text=text,stream=source,end=end),
                     ensure_ascii=False)+"\n" for text,source,end in items]
    data="".join(rows)
    try:
        data.encode("utf8")
    except UnicodeEncodeError:
        data=data.encode("utf8","backslashreplace").decode("utf8")
    stream.write(data)
    stream.flush()
