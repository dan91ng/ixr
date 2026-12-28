"""Fake internet for the stage-0 lab. Runs only inside an isolated network namespace.

Every server says who it is, so a reply proves which way the traffic went:
  node1..node3  traffic left through that landing node
  direct@<ip>   traffic left the relay itself (a leak, unless the test wants it)
"""
import asyncio, json, ssl, sys, time
from dnslib import DNSRecord, RR, A, AAAA, QTYPE

LOG = open(sys.argv[1], "a", buffering=1)
CERT, KEY = sys.argv[2], sys.argv[3]
V4 = {
    "loop.test": "127.0.0.1", "lan.test": "192.168.1.1", "ten.test": "10.1.2.3",
    "meta.test": "169.254.169.254", "pub.test": "11.22.33.44", "dn42ip.test": "172.20.5.5",
    "node2.test": "127.0.0.1", "probe.test": "11.22.0.80", "cgnat.test": "100.64.0.1",
    "a.two.example": "11.22.2.2", "other.example": "11.22.3.3",
}
V6 = {"loop6.test": "::1", "ula.test": "fc00::1"}
seen = {}


def log(**kw):
    LOG.write(json.dumps({"t": round(time.time(), 3), **kw}) + "\n")


def answer(raw, via):
    q = DNSRecord.parse(raw)
    name = str(q.q.qname).rstrip(".").lower()
    qtype = QTYPE[q.q.qtype]
    log(kind="dns", via=via, name=name, qtype=qtype)
    r = q.reply()
    if qtype == "A":
        ip = V4.get(name)
        if name.endswith(".dn42"):
            ip = "172.20.5.5"
        if name == "rebind.test":  # public answer first, loopback afterwards
            seen[name] = seen.get(name, 0) + 1
            ip = "11.22.33.44" if seen[name] == 1 else "127.0.0.1"
        if ip:
            r.add_answer(RR(name, QTYPE.A, rdata=A(ip), ttl=0))
    elif qtype == "AAAA" and name in V6:
        r.add_answer(RR(name, QTYPE.AAAA, rdata=AAAA(V6[name]), ttl=0))
    return r.pack()


def echo(who):
    async def handle(rd, wr):
        me = who or "direct@" + wr.get_extra_info("sockname")[0]
        try:
            while data := await rd.read(65536):
                if data.startswith(b"GET "):
                    wr.write(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
                else:
                    wr.write(me.encode() + b"|" + data)
                await wr.drain()
        except OSError:
            pass
        finally:
            wr.close()
    return handle


def dns_tcp(via):
    async def handle(rd, wr):
        try:
            while True:
                n = int.from_bytes(await rd.readexactly(2), "big")
                out = answer(await rd.readexactly(n), via)
                wr.write(len(out).to_bytes(2, "big") + out)
                await wr.drain()
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            wr.close()
    return handle


class UdpDns(asyncio.DatagramProtocol):
    def __init__(self, via): self.via = via
    def connection_made(self, t): self.t = t
    def datagram_received(self, d, a): self.t.sendto(answer(d, self.via), a)


class UdpEcho(asyncio.DatagramProtocol):
    def __init__(self, who): self.who = who
    def connection_made(self, t): self.t = t
    def datagram_received(self, d, a): self.t.sendto(self.who.encode() + b"|" + d, a)


async def doh(scope, receive, send):
    if scope["type"] != "http":
        return
    body = b""
    while True:
        m = await receive()
        body += m.get("body", b"")
        if not m.get("more_body"):
            break
    port = scope["server"][1]
    via = f"node{port - 4430}" if 4431 <= port <= 4433 else "direct"
    out = answer(body, via + "/doh")
    await send({"type": "http.response.start", "status": 200,
                "headers": [(b"content-type", b"application/dns-message")]})
    await send({"type": "http.response.body", "body": out})


async def main():
    from hypercorn.asyncio import serve
    from hypercorn.config import Config
    loop = asyncio.get_running_loop()
    for n in (1, 2, 3):
        await asyncio.start_server(echo(f"node{n}"), "127.0.0.1", 9100 + n)
        await asyncio.start_server(dns_tcp(f"node{n}"), "127.0.0.1", 5300 + n)
        await loop.create_datagram_endpoint(lambda n=n: UdpEcho(f"node{n}"), ("127.0.0.1", 9100 + n))
    for host in ("0.0.0.0", "::"):
        try:
            await asyncio.start_server(echo(None), host, 8080)
        except OSError as e:  # kernel without IPv6
            log(kind="no-listen", host=host, error=str(e))
    await loop.create_datagram_endpoint(lambda: UdpEcho("direct"), ("0.0.0.0", 8080))
    await asyncio.start_server(dns_tcp("direct"), "0.0.0.0", 53)
    # /etc/resolv.conf inside the namespace points here: these are operating-system lookups
    await loop.create_datagram_endpoint(lambda: UdpDns("os"), ("11.22.0.53", 53))
    cfg = Config()
    cfg.bind = [f"127.0.0.1:{4430 + n}" for n in (1, 2, 3)] + ["0.0.0.0:443"]
    cfg.certfile, cfg.keyfile, cfg.alpn_protocols = CERT, KEY, ["h2", "http/1.1"]
    cfg.loglevel = "ERROR"
    log(kind="ready")
    await serve(doh, cfg)

asyncio.run(main())
