from concurrent.futures import ThreadPoolExecutor
import socket, struct, contextlib, io, json, tempfile, pathlib, unittest
import pluto_rx as rx
from unittest.mock import patch

xml = ('<?xml version="1.0" encoding="utf-8"?><!DOCTYPE context [<!ELEMENT context (device | context-attribute)*>]>'
       '<context name="local" version-major="0" version-minor="24" version-git="v0.24">'
       '<context-attribute name="hw_model" value="Analog Devices PlutoSDR Rev.C (Z7010-AD9363A)"/>'
       '<context-attribute name="fw_version" value="v0.37-dirty"/>'
       '<device id="iio:device0" name="ad9361-phy"/>'
       '<device id="iio:device3" name="cf-ad9361-dds-core-lpc"/>'
       '<device id="iio:device4" name="cf-ad9361-lpc">' +
       ''.join(f'<channel id="voltage{i}" type="input"><scan-element index="{i}" format="le:S12/16&gt;&gt;0" /></channel>' for i in [1,0,2,3]) +
       '</device></context>').encode()
rxblock = struct.pack('<hhhh',-2048,2047,333,-2)*32768

def serve(sock,case):
    def send_str(data):
        sock.sendall(str(len(data)).encode()+b'\n'+data+b'\n')
    with sock, sock.makefile('rb') as read:
        sock.settimeout(6)
        assert read.readline()==b'PRINT\r\n'
        if case=='wrong_format':
            send_str(xml.replace(b'S12',b'U16'))
            assert not read.read()
            return
        send_str(xml)
        assert read.readline()==b'READ iio:device4 INPUT voltage0 sampling_frequency\r\n'
        send_str(b'2000000\0')
        assert read.readline()==b'READ iio:device0 OUTPUT altvoltage0 frequency\r\n'
        send_str(b'1574919998\0')
        if case in ('read_only','no_directory'):
            assert not read.read()
            return
        assert read.readline()==b'OPEN iio:device4 65536 00000003\r\n'
        if case=='busy':
            sock.sendall(b'-16\n')
            return
        sock.sendall(b'0\n')
        assert read.readline()==b'READBUF iio:device4 8388608\r\n'
        if case=='mask':
            sock.sendall(b'262144\n0000000f\n')
            return
        if case=='truncated':
            sock.sendall(b'262144\n00000003\n'+rxblock[:12])
            return
        if case=='zero':
            sock.sendall(b'0\n')
            return
        for i in range(32):
            sock.sendall(b'262144\n')
            if i==0: sock.sendall(b'00000003\n')
            sock.sendall(rxblock[:111])
            sock.sendall(rxblock[111:])
        assert read.readline()==b'CLOSE iio:device4\r\n'
        sock.sendall(b'0\n')
        assert not read.read()

class TestRadio(unittest.TestCase):
    def test_check(self):
        for case, err in [('read_only',None),('no_directory','Cannot write'),('wrong_format','Unexpected RX'),('busy','Device or resource busy'),('mask','mask'),('truncated','short read'),('zero','invalid chunk'),('receive',None)]:
            with self.subTest(case=case),tempfile.TemporaryDirectory() as d,ThreadPoolExecutor(1) as pool:
                root=pathlib.Path(d)
                a,b=socket.socketpair()
                a.settimeout(5)
                f=pool.submit(serve,b,case)
                out=io.StringIO()
                with patch.object(rx,'ADDRESS',('192.0.2.1',30431)),patch.object(rx.socket,'create_connection',return_value=a) as sock,patch.object(rx,'STORAGE',root/'missing' if case=='no_directory' else root),contextlib.redirect_stdout(out):
                    if err:
                        with self.assertRaisesRegex((OSError,ValueError),err):
                            rx.run(True)
                    else: rx.run(case!='read_only')
                    sock.assert_called_once_with(('192.0.2.1',30431),timeout=5)
                f.result()
                if case=='receive':
                    p,=root.iterdir()
                    self.assertEqual((p/'rx.ci16').read_bytes(),rxblock*32)
                    meta=json.loads((p/'rx.json').read_text())
                    self.assertEqual(meta['min_iq'],[-2048,-2])
                    self.assertEqual(meta['max_iq'],[333,2047])
                    self.assertEqual(meta['sample_rate_hz'],2000000)
                    self.assertEqual(meta['bytes'],8388608)
                    self.assertEqual(meta['rx_lo_hz'],1574919998)
                    self.assertEqual(meta['complex_samples'],2097152)
                    self.assertEqual(p.stat().st_mode & 0o777,0o700)
                else:
                    self.assertEqual(list(root.iterdir()),[])
                print('PASS',case)
                if case=='read_only':print(out.getvalue())

if __name__=='__main__':unittest.main()
