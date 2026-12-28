/**
 * @file unrecorded_static_bug_algo.c
 * @brief 反面教材与对照示例：未写入 MandomAlgoState_t 的 C static 滤波器状态导致快照恢复失败
 *
 * 说明：
 * - MCKP 状态快照（MandomCheckpoint_t）只能保存并恢复 MandomAlgoState_t 结构体（含 user_mem[8]）中显式声明的状态；
 * - 若算法内部使用函数作用域 static 变量或文件全局静态变量保存低通滤波历史、斜坡位置或状态机阶段，
 *   从中段快照恢复回放时，该隐藏 static 变量仍处于 0（或残留上一次回放的脏值），会在恢复首帧立即产生输出分歧！
 * - 正确做法：将自定义滤波器/多圈角度状态放入 state->user_mem[0..7]（定义 MANDOM_FIX_STATIC_BUG=1 查看正确写法）。
 */

#include "../mandom_algo_api.h"

#ifndef MANDOM_FIX_STATIC_BUG
#define MANDOM_FIX_STATIC_BUG 0
#endif

static double clamp_val(double v, double lo, double hi)
{
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}

MANDOM_EXPORT void Mandom_AlgoStep(
    const MandomAlgoInput_t *in,
    MandomAlgoState_t       *state,
    const MandomAlgoParam_t *param,
    MandomAlgoOutput_t      *out)
{
    double dt = (in->dt > 1e-6) ? in->dt : 0.001;
    double err = in->target - in->measure;

#if MANDOM_FIX_STATIC_BUG
    /* 正确：显式存入 state->user_mem[0]，随 MCKP 快照一起导出和恢复 */
    double lpf_rate = 0.88 * state->user_mem[0] + 0.12 * in->rate;
    state->user_mem[0] = lpf_rate;
#else
    /* 错误：隐藏在 C 函数内部 static 变量中，MCKP 快照无法捕获或重置它！ */
    static double s_hidden_lpf_rate = 0.0;
    s_hidden_lpf_rate = 0.88 * s_hidden_lpf_rate + 0.12 * in->rate;
    double lpf_rate = s_hidden_lpf_rate;
#endif

    state->integral = clamp_val(state->integral + err * dt, -param->max_i, param->max_i);
    double p_out = param->kp * err;
    double i_out = param->ki * state->integral;
    double d_out = -param->kd * lpf_rate;
    double total = clamp_val(p_out + i_out + d_out, -param->max_out, param->max_out);

    state->prev_err    = err;
    state->prev_target = in->target;
    state->prev_d      = d_out;
    state->last_out    = total;
    state->tick       += 1;

    out->cmd_out  = total;
    out->p_term   = p_out;
    out->i_term   = i_out;
    out->d_term     = d_out;
    out->aux_out[0] = lpf_rate;
}
