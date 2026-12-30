"""通用/VOFA+ 数值表导入。文件只读，映射和时间设置随工程保存。"""
import csv
import io
import math
import re
from decimal import Decimal, InvalidOperation
from itertools import islice
from statistics import median

from blackbox_codec import MandomHeader, MandomFrame, MandomChannelDesc, MANDOM_V2_VERSION

ROLE_NAMES = [
    {"target", "ref", "setpoint", "目标", "目标值", "目标转速", "目标角度"},
    {"feedback", "measure", "actual", "反馈", "反馈值", "实际转速", "实际角度"},
    {"rate", "gyro", "velocity", "角速度", "速度", "实际角速度"},
    {"output", "cmd_out", "cmd", "out", "控制输出", "输出", "输出电流", "实际力矩"},
]


def firewater_rows(lines, tag):
    for line_no, line in enumerate(lines, 1):
        if not line.strip():
            yield line
            continue
        prefix, sep, data = line.partition(":")
        if not sep or prefix.strip() != tag:
            raise ValueError(f"第 {line_no} 行与 FireWater 前缀 {tag} 不一致，请分开导入不同数据流")
        yield data


def table(raw):
    for encoding in (("utf-16",) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")):
        try:
            text = raw.decode(encoding).strip()
            break
        except UnicodeError:
            continue
    else:
        raise ValueError("请将表格另存为 UTF-8 CSV")
    if not text or "\0" in text:
        raise ValueError("请使用非空文本表格")
    first = text.splitlines()[0]
    sep = max(",;\t", key=first.count)
    # 仅把首列「名称:数值」按单一 FireWater 流处理，保留普通表头和数值时间列。
    tag = None
    prefix, marker, value = first.split(sep, 1)[0].partition(":")
    if marker and re.fullmatch(r"[^\W\d][\w.-]{0,63}", prefix.strip()):
        try:
            float(value)
            tag = prefix.strip()
        except ValueError:
            pass
    lines = io.StringIO(text, newline="")
    rows = firewater_rows(lines, tag) if tag else lines
    return csv.reader(rows, delimiter=sep, strict=True), tag


def preview(raw):
    reader, tag = table(raw)
    first = next(reader)
    try:
        [float(v) for v in first]
        header = False
    except ValueError:
        header = True
    if tag:
        header = False
    index, unit = None, ""
    for i, title in enumerate(first):
        match = re.fullmatch(r"(?:t|time|timestamp|时间|时间戳)[ _(\[]*(us|µs|μs|ms|s|微秒|毫秒|秒)?[)\]]*", title.strip().lower())
        if match:
            index = i
            u = match.group(1)
            unit = {"微秒":"us", "µs":"us", "μs":"us", "毫秒":"ms", "秒":"s"}.get(u, u or "")
            break
    # 仅返回少量预览行，供用户在选择时间单位时估算频率。
    rows = list(islice(reader, 32))
    return dict(first=first, example=rows[0] if rows else [], rows=rows, header=header, time=index, unit=unit, stream=tag)


def decode(raw, name, options):
    reader, tag = table(raw)
    first = next(reader)
    head = options.get("header") is True
    if tag and head:
        raise ValueError("FireWater 第一行是数据，请取消勾选首行为通道名称")
    columns = first if head else [f"CH{i+1}" for i in range(len(first))]
    clock = options.get("time")
    unit = options.get("unit")
    scale = {"us":1, "ms":1000, "s":1000000}.get(unit)
    if clock is not None and (type(clock) is not int or not 0 <= clock < len(columns) or (not scale and options.get("fixed") is not True)):
        raise ValueError("请选择时间列及时间单位")
    hz = int(options.get("hz") or 0)
    # 保留原时间列索引，让改用固定 Hz 后仍能恢复时间戳，且时间列不会变成数据通道。
    fixed = clock is None or options.get("fixed") is True
    if fixed and not 1 <= hz <= 1000000:
        raise ValueError("无时间列时请填写真实记录频率")
    selected = [i for i in range(len(columns)) if i != clock]
    if not selected:
        raise ValueError("缺少数值通道")
    channels = []
    for j, i in enumerate(selected):
        title = columns[i].strip() or f"CH{i+1}"
        match = re.fullmatch(r"(.+?)\s*[\[(]([^\])]+)[\])]", title)
        key, suffix = match.groups() if match else (title, "")
        role = next((k for k, names in enumerate(ROLE_NAMES, 1) if key.lower() in names), 0)
        channels.append(MandomChannelDesc(key, suffix, role, j))
    # 列名只是映射建议，看到波形不等于已确认工程输入。
    frames, timestamps = [], []
    origin = None
    wrap_offset = 0
    prev_raw_ts = None
    if not head:
        reader, _ = table(raw)
    for row in reader:
        line = reader.line_num
        if not row:
            continue
        if len(row) != len(columns):
            raise ValueError(f"第 {line} 行有 {len(row)} 列，应为 {len(columns)} 列")
        if fixed:
            ts = round(len(frames)*1000000/hz)
        else:
            try:
                value = Decimal(row[clock].strip()) * scale
                if not value.is_finite():
                    raise ValueError
                raw_ts = int(round(value))
                if unit == "us" and prev_raw_ts is not None and (raw_ts - prev_raw_ts) < -(1 << 31) and 0 <= raw_ts < (1 << 32) and 0 <= prev_raw_ts < (1 << 32):
                    # 自动展开 32 位微秒计数器自然溢出回绕
                    wrap_offset += (1 << 32)
                prev_raw_ts = raw_ts
                unwrapped = value + wrap_offset
                if origin is None:
                    origin = unwrapped
                ts = int(round(unwrapped - origin))
            except (InvalidOperation, ValueError, OverflowError):
                raise ValueError(f"第 {line} 行时间无效，请使用数值时间戳") from None
            if timestamps and ts <= timestamps[-1]:
                raise ValueError(f"第 {line} 行时间重复或倒退，请检查单位和时间列")
        values = []
        for i in selected:
            try:
                x = float(row[i])
                if not math.isfinite(x):
                    raise ValueError
            except ValueError:
                raise ValueError(f"第 {line} 行第 {i+1} 列不是有效数值") from None
            values.append(x)
        timestamps.append(ts)
        frames.append(MandomFrame(ts, custom_values=values, valid_roles=frozenset()))
    if len(frames) < 2:
        raise ValueError("至少需要两行数据")
    if not fixed:
        hz = max(1, round(1e6 / median(b-a for a,b in zip(timestamps, timestamps[1:]))))
    header = MandomHeader(0, 0, hz, len(frames), 0, name, version=MANDOM_V2_VERSION,
                          channels=channels, frame_size=0)
    return header, frames
