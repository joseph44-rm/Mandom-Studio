"""VOFA+ 数值流。按声明的列数定帧，不发送控制命令，不解析图像。"""
import math
import re
import struct


class VofaRecorder:
    MAX_FRAMES = 100_000
    MAX_BYTES = 16 * 1024 * 1024

    def __init__(self, mode, hz, channels, names=None):
        if mode not in ("firewater", "justfloat"):
            raise ValueError("不支持的串口协议")
        if not 1 <= hz <= 1_000_000 or not 1 <= channels <= 32:
            raise ValueError("请填写有效记录频率和 1 到 32 个通道")
        self.mode, self.hz, self.channels = mode, hz, channels
        self.binary = mode == "justfloat"
        self.tail = b"\x00\x00\x80\x7f" if self.binary else b"\n"
        self.codec = struct.Struct(f"<{channels}f")
        self.max_payload = self.codec.size if self.binary else 4096
        self.buf = bytearray()
        self.skipping = False
        self.frames = self.rejected = self.bytes_rx = 0
        if names is None:
            names = [f"CH{i+1}" for i in range(channels)]
        if not isinstance(names, list) or len(names) != channels or not all(
                isinstance(x, str) and re.fullmatch(r"[\w\u4e00-\u9fff][\w .()/°%µ\[\]·-]{0,63}", x)
                for x in names):
            raise ValueError("通道名须与通道数一致，每项 1～64 字，以文字、数字或下划线开头，可带单位如 反馈(rpm)")
        if len({s.casefold() for s in ["t_us", *names]}) != channels + 1:
            raise ValueError("请使用不同的通道名，t_us 保留给时间列")
        self.names = names
        self.latest = None
        self.csv = bytearray(("t_us," + ",".join(names) + "\n").encode("utf-8"))

    @property
    def full(self):
        return self.frames >= self.MAX_FRAMES or len(self.csv) >= self.MAX_BYTES

    def _parse(self, payload):
        if self.binary:
            if len(payload) != self.codec.size:
                return None
            values = self.codec.unpack(payload)
        else:
            prefix, sep, fields = payload.partition(b":")
            if sep and prefix.strip().lower() == b"image":
                raise ValueError("不支持 VOFA+ 图像流，请关闭图像发送后重试")
            fields = (fields if sep else payload).strip().split(b",")
            if len(fields) != self.channels:
                return None
            try:
                values = tuple(map(float, fields))
            except ValueError:
                return None
        return values if all(map(math.isfinite, values)) else None

    def feed(self, chunk):
        self.bytes_rx += len(chunk)
        self.buf.extend(chunk)
        while not self.full:
            pos = self.buf.find(self.tail)
            if self.binary and not self.skipping and 0 <= pos < self.codec.size and pos % 4:
                # 两个有限浮点数交界处也可能出现帧尾字节，优先核对定长边界。
                if len(self.buf) < self.codec.size + 4:
                    return
                if self.buf.startswith(self.tail, self.codec.size):
                    pos = self.codec.size
            if pos < 0:
                # 长时间失步只保留可能的帧尾前缀，丢弃到下一次完整分隔。
                if len(self.buf) > self.max_payload + len(self.tail) - 1:
                    self.skipping = True
                    del self.buf[:len(self.buf) - len(self.tail) + 1]
                return
            payload = bytes(self.buf[:pos])
            del self.buf[:pos + len(self.tail)]
            bad = self.skipping or pos > self.max_payload
            self.skipping = False
            if not bad and not self.binary and not payload.strip():
                continue
            values = None if bad else self._parse(payload)
            if values is None:
                self.rejected += 1
                continue
            # VOFA+ 无序号。此时间是有效样本按用户指定频率排列的相对时间。
            us = round(self.frames * 1_000_000 / self.hz)
            precision = ".9g" if self.binary else ".17g"
            fields = ",".join(format(v, precision) for v in values)
            self.csv.extend(f"{us},{fields}\n".encode("ascii"))
            self.latest = tuple(values)
            self.frames += 1

    def finish(self):
        if not self.full and (self.skipping or (self.buf if self.binary else self.buf.strip())):
            self.rejected += 1
        self.buf.clear()
        self.skipping = False
        return bytes(self.csv)
