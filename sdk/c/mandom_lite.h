/**
 * @file mandom_lite.h
 * @brief Mandom 极简单头文件黑匣子（适合电控组 5 分钟上手，零 malloc、零额外 .c 文件）
 *
 * 适用场景：
 * - 日常调 PID / 查偶发抽搐：复制这一个 .h 进 Keil / CubeIDE / CLion 即可用，
 *   无需配置 DMA 发送完成回调、ACK 状态机或 Checkpoint 快照。
 * - 比赛正式版若需要异步 DMA + 断线重传 + 防误删保护，请切换至完整版 mandom.h / MXPT v1.2。
 *
 * 编译期总开关：加入 -DMANDOM_ENABLE=0 可彻底移除静态缓冲区与全部采样代码（0 字节 RAM）。
 */

#ifndef MANDOM_LITE_H
#define MANDOM_LITE_H

#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

#ifndef MANDOM_ENABLE
#define MANDOM_ENABLE 1
#endif

typedef int (*MandomLiteWriteFn_t)(const uint8_t *data, size_t len, void *ctx);

#if !MANDOM_ENABLE

#define MANDOM_LITE_DEF(inst, ch_count, cap_frames, sample_hz) \
    static inline void inst##_Push(uint32_t ts_us, const float *v, uint16_t fault) { (void)ts_us; (void)v; (void)fault; } \
    static inline void inst##_Freeze(void) {} \
    static inline int  inst##_IsFrozen(void) { return 0; } \
    static inline void inst##_Reset(void) {} \
    static inline int  inst##_DumpCSV(MandomLiteWriteFn_t w, void *c, const char *const *n) { (void)w; (void)c; (void)n; return 0; } \
    static inline int  inst##_DumpV2(MandomLiteWriteFn_t w, void *c, const char *scene, const char *const *n, const char *const *u, const uint8_t *r) { (void)w; (void)c; (void)scene; (void)n; (void)u; (void)r; return 0; }

#else

#if defined(__GNUC__) || defined(__clang__)
#define MANDOM_LITE_PACKED __attribute__((packed))
#else
#define MANDOM_LITE_PACKED
#endif

#pragma pack(push, 1)
typedef struct MANDOM_LITE_PACKED {
    char     magic[4];
    uint16_t version;
    uint16_t sample_size;
    uint8_t  channel_count;
    uint8_t  flags;
    uint16_t sample_rate_hz;
    uint32_t frame_count;
    uint32_t trigger_index;
    uint8_t  trigger_reason;
    uint8_t  robot_type;
    uint16_t reserved;
    char     scene_name[40];
} MandomLiteV2Hdr_t;

typedef struct MANDOM_LITE_PACKED {
    char    name[16];
    char    unit[8];
    uint8_t role;
    uint8_t color_idx;
    uint8_t reserved[6];
} MandomLiteV2Desc_t;
#pragma pack(pop)

static inline uint16_t MandomLite_CRC16Step(uint16_t crc, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; ++i) {
        crc ^= (uint16_t)((uint16_t)data[i] << 8);
        for (int b = 0; b < 8; ++b) {
            crc = (crc & 0x8000u) ? (uint16_t)((crc << 1) ^ 0x1021u) : (uint16_t)(crc << 1);
        }
    }
    return crc;
}

static inline void MandomLite_CopyUtf8(char *dst, size_t cap, const char *src)
{
    memset(dst, 0, cap);
    if (!src || cap == 0u) return;
    size_t len = strlen(src);
    if (len >= cap) len = cap - 1u;
    /* 避免截断 UTF-8 多字节字符 */
    while (len > 0u && (((uint8_t)src[len]) & 0xC0u) == 0x80u) {
        len--;
    }
    memcpy(dst, src, len);
}

static inline int MandomLite_WriteAll(MandomLiteWriteFn_t w, void *ctx, const uint8_t *buf, size_t len)
{
    if (!w) return -1;
    return w(buf, len, ctx);
}

static inline uint8_t MandomLite_MapFaultReason(uint16_t fault)
{
    if (fault & (1u << 5)) return 5u; /* 24V 供电切断 */
    if (fault & (1u << 4)) return 4u; /* 缓冲能量不足 */
    if (fault & (1u << 0)) return 2u; /* 过流 / 堵转 */
    if (fault & (1u << 6)) return 3u; /* 陀螺仪 / 震荡异常 */
    if (fault & ((1u << 2) | (1u << 3))) return 6u; /* 视觉丢帧或大阶跃 */
    if (fault & (1u << 7)) return 1u; /* 手动触发 */
    return fault ? 2u : 0u;
}

/**
 * 声明一个静态极简黑匣子实例。
 * 示例：MANDOM_LITE_DEF(bb, 4, 3000, 1000);  // 4通道, 3000帧(3秒), 1000Hz
 *   提供：bb_Push / bb_Freeze / bb_IsFrozen / bb_Reset / bb_DumpCSV / bb_DumpV2
 */
#define MANDOM_LITE_DEF(inst, ch_count, cap_frames, sample_hz) \
    static uint32_t inst##_ts[(cap_frames)]; \
    static float    inst##_val[(cap_frames)][(ch_count)]; \
    static uint16_t inst##_flt[(cap_frames)]; \
    static uint32_t inst##_wr = 0u; \
    static uint32_t inst##_cnt = 0u; \
    static uint32_t inst##_post = 0u; \
    static uint32_t inst##_trig_pos = 0u; \
    static uint8_t  inst##_trig_reason = 0u; \
    static uint8_t  inst##_state = 0u; /* 0=录制 1=补录 2=冻结 */ \
    \
    static inline void inst##_Reset(void) { \
        inst##_wr = 0u; inst##_cnt = 0u; inst##_post = 0u; \
        inst##_trig_pos = 0u; inst##_trig_reason = 0u; inst##_state = 0u; \
    } \
    static inline int inst##_IsFrozen(void) { return inst##_state == 2u; } \
    static inline void inst##_Freeze(void) { \
        if (inst##_state == 0u && inst##_cnt > 0u) { \
            inst##_trig_pos = inst##_cnt - 1u; \
            inst##_trig_reason = 1u; /* 手动冻结 */ \
            inst##_post = (cap_frames) / 5u; \
            inst##_state = (inst##_post == 0u) ? 2u : 1u; \
        } \
    } \
    static inline void inst##_Push(uint32_t ts_us, const float *v, uint16_t fault) { \
        if (inst##_state == 2u || !v) return; \
        uint32_t i = inst##_wr; \
        inst##_ts[i] = ts_us; \
        for (uint32_t c = 0u; c < (uint32_t)(ch_count); ++c) inst##_val[i][c] = v[c]; \
        inst##_flt[i] = fault; \
        inst##_wr = (i + 1u) % (uint32_t)(cap_frames); \
        if (inst##_cnt < (uint32_t)(cap_frames)) inst##_cnt++; \
        if (inst##_state == 0u && fault != 0u) { \
            inst##_post = (uint32_t)(cap_frames) / 5u; \
            inst##_trig_pos = (inst##_cnt > 0u) ? (inst##_cnt - 1u) : 0u; \
            inst##_trig_reason = MandomLite_MapFaultReason(fault); \
            inst##_state = (inst##_post == 0u) ? 2u : 1u; \
        } else if (inst##_state == 1u) { \
            if (inst##_post > 0u) inst##_post--; \
            if (inst##_post == 0u) { \
                uint32_t post_n = (uint32_t)(cap_frames) / 5u; \
                inst##_trig_pos = (inst##_cnt > post_n) ? (inst##_cnt - 1u - post_n) : 0u; \
                inst##_state = 2u; \
            } \
        } \
    } \
    /* 导出标准 CSV（展开 uint32 微秒回绕为相对单调时间戳，可直接拖进 Mandom-Studio） */ \
    static inline int inst##_DumpCSV(MandomLiteWriteFn_t w, void *ctx, const char *const *names) { \
        if (!w || inst##_cnt == 0u) return -1; \
        char line[512]; \
        int pos = snprintf(line, sizeof(line), "t_us"); \
        if (pos < 0) return -1; \
        for (uint32_t c = 0u; c < (uint32_t)(ch_count) && (size_t)pos < sizeof(line); ++c) { \
            const char *nm = (names && names[c]) ? names[c] : "ch"; \
            int k = snprintf(line + pos, sizeof(line) - (size_t)pos, ",%s", nm); \
            if (k < 0) return -1; \
            pos += k; \
        } \
        if ((size_t)pos + 2u > sizeof(line)) return -1; \
        line[pos++] = '\n'; \
        if (MandomLite_WriteAll(w, ctx, (const uint8_t *)line, (size_t)pos) != 0) return -1; \
        uint32_t oldest = (inst##_cnt < (uint32_t)(cap_frames)) ? 0u : inst##_wr; \
        uint32_t prev_ts = inst##_ts[oldest]; \
        uint64_t rel_us = 0u; \
        for (uint32_t n = 0u; n < inst##_cnt; ++n) { \
            uint32_t idx = (oldest + n) % (uint32_t)(cap_frames); \
            uint32_t cur_ts = inst##_ts[idx]; \
            if (n > 0u) { \
                /* 无符号差值天然展开 uint32 回绕（约 71.5 分钟一次） */ \
                rel_us += (uint64_t)(uint32_t)(cur_ts - prev_ts); \
                prev_ts = cur_ts; \
            } \
            pos = snprintf(line, sizeof(line), "%llu", (unsigned long long)rel_us); \
            if (pos < 0) return -1; \
            for (uint32_t c = 0u; c < (uint32_t)(ch_count) && (size_t)pos < sizeof(line); ++c) { \
                int k = snprintf(line + pos, sizeof(line) - (size_t)pos, ",%.6g", (double)inst##_val[idx][c]); \
                if (k < 0) return -1; \
                pos += k; \
            } \
            if ((size_t)pos + 2u > sizeof(line)) return -1; \
            line[pos++] = '\n'; \
            if (MandomLite_WriteAll(w, ctx, (const uint8_t *)line, (size_t)pos) != 0) return -1; \
        } \
        return 0; \
    } \
    /* 导出标准 .mandom V2 二进制（自带通道名/单位/故障标志/真实触发原因/CRC16） */ \
    static inline int inst##_DumpV2(MandomLiteWriteFn_t w, void *ctx, const char *scene, \
                                    const char *const *names, const char *const *units, \
                                    const uint8_t *roles) { \
        if (!w || inst##_cnt == 0u || (ch_count) < 1 || (ch_count) > 32) return -1; \
        MandomLiteV2Hdr_t hdr; \
        memset(&hdr, 0, sizeof(hdr)); \
        hdr.magic[0] = 'M'; hdr.magic[1] = 'N'; hdr.magic[2] = 'D'; hdr.magic[3] = 'M'; \
        hdr.version = 0x0200u; \
        hdr.sample_size = (uint16_t)(4u + 4u * (uint32_t)(ch_count) + 2u); \
        hdr.channel_count = (uint8_t)(ch_count); \
        hdr.flags = 0x01u; \
        hdr.sample_rate_hz = (uint16_t)(sample_hz); \
        hdr.frame_count = inst##_cnt; \
        hdr.trigger_index = (inst##_trig_pos < inst##_cnt) ? inst##_trig_pos : 0u; \
        hdr.trigger_reason = (inst##_state != 0u) ? (inst##_trig_reason ? inst##_trig_reason : 1u) : 0u; \
        MandomLite_CopyUtf8(hdr.scene_name, sizeof(hdr.scene_name), scene ? scene : "MandomLite"); \
        uint16_t crc = 0xFFFFu; \
        crc = MandomLite_CRC16Step(crc, (const uint8_t *)&hdr, sizeof(hdr)); \
        if (MandomLite_WriteAll(w, ctx, (const uint8_t *)&hdr, sizeof(hdr)) != 0) return -1; \
        for (uint32_t c = 0u; c < (uint32_t)(ch_count); ++c) { \
            MandomLiteV2Desc_t desc; \
            memset(&desc, 0, sizeof(desc)); \
            if (names && names[c]) MandomLite_CopyUtf8(desc.name, sizeof(desc.name), names[c]); \
            else { snprintf(desc.name, sizeof(desc.name), "ch_%lu", (unsigned long)c); } \
            if (units && units[c]) MandomLite_CopyUtf8(desc.unit, sizeof(desc.unit), units[c]); \
            desc.role = roles ? roles[c] : 0u; \
            desc.color_idx = (uint8_t)c; \
            crc = MandomLite_CRC16Step(crc, (const uint8_t *)&desc, sizeof(desc)); \
            if (MandomLite_WriteAll(w, ctx, (const uint8_t *)&desc, sizeof(desc)) != 0) return -1; \
        } \
        uint32_t oldest = (inst##_cnt < (uint32_t)(cap_frames)) ? 0u : inst##_wr; \
        for (uint32_t n = 0u; n < inst##_cnt; ++n) { \
            uint32_t idx = (oldest + n) % (uint32_t)(cap_frames); \
            uint32_t ts = inst##_ts[idx]; \
            uint16_t flt = inst##_flt[idx]; \
            crc = MandomLite_CRC16Step(crc, (const uint8_t *)&ts, sizeof(ts)); \
            crc = MandomLite_CRC16Step(crc, (const uint8_t *)inst##_val[idx], sizeof(float) * (uint32_t)(ch_count)); \
            crc = MandomLite_CRC16Step(crc, (const uint8_t *)&flt, sizeof(flt)); \
            if (MandomLite_WriteAll(w, ctx, (const uint8_t *)&ts, sizeof(ts)) != 0) return -1; \
            if (MandomLite_WriteAll(w, ctx, (const uint8_t *)inst##_val[idx], sizeof(float) * (uint32_t)(ch_count)) != 0) return -1; \
            if (MandomLite_WriteAll(w, ctx, (const uint8_t *)&flt, sizeof(flt)) != 0) return -1; \
        } \
        uint16_t foot[2] = { crc, 0u }; \
        if (MandomLite_WriteAll(w, ctx, (const uint8_t *)foot, sizeof(foot)) != 0) return -1; \
        return 0; \
    }

#endif /* MANDOM_ENABLE */

#ifdef __cplusplus
}
#endif

#endif /* MANDOM_LITE_H */
