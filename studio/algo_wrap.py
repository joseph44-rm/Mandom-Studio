"""极简控制公式 -> 标准 Mandom_AlgoStep C99 代码套壳器（零隐藏状态、100% 透明可审）。

让电控同学不用手动记 MandomAlgoInput_t / State / Param / Output 四个结构体与
MANDOM_EXPORT 宏，只需写几行普通计算公式（如 err = target - measure; integral += err * dt; out = ...），
即可一键展开成可编译的完整 C99 Mandom_AlgoStep 源码。
"""

from __future__ import annotations

SIMPLE_PID_FORMULA = """/* 只需写核心控制公式（不用管结构体和指针；与「快速 PID」前馈和积分限幅公式完全一致）
 * 可用输入: dt target measure rate prev_measure power_limit power_actual buffer_energy motor_rpm vision_valid vision_age_ms ctrl_mode
 * 可用参数: kp ki kd kf max_out max_i aux[0..7]
 * 跨拍状态: integral prev_err prev_target filtered_target prev_d last_out mem[0..7] tick
 * 写回输出: out p i d   内置函数: clamp(值, 限幅)（限幅 <= 0 表示不限幅）
 */
double err = target - measure;
double p_val = kp * err;

integral += err * dt;
if (max_i > 0.0) {
    integral = (fabs(ki) > 1e-9) ? clamp(integral, max_i / fabs(ki)) : 0.0;
}
double i_val = (max_i > 0.0) ? clamp(ki * integral, max_i) : (ki * integral);

double d_val = -kd * rate;
double ff_val = (tick > 0u) ? (kf * ((target - prev_target) / dt)) : 0.0;
double total = clamp(p_val + i_val + d_val + ff_val, max_out);

prev_err = err;
prev_target = target;
p = p_val;
i = i_val;
d = d_val;
out = total;
"""

STANDARD_C_TEMPLATE = """#include "mandom_algo_api.h"
#include <math.h>

static double clamp_val(double v, double limit)
{
    if (limit <= 0.0) return v;
    if (v > limit) return limit;
    if (v < -limit) return -limit;
    return v;
}

MANDOM_EXPORT void Mandom_AlgoStep(const MandomAlgoInput_t *in,
                                   MandomAlgoState_t *state,
                                   const MandomAlgoParam_t *param,
                                   MandomAlgoOutput_t *out)
{
    double dt = (in->dt > 1e-6) ? in->dt : 0.001;
    double err = in->target - in->measure;
    double p_term = param->kp * err;

    state->integral += err * dt;
    if (param->max_i > 0.0) {
        state->integral = (fabs(param->ki) > 1e-9)
            ? clamp_val(state->integral, param->max_i / fabs(param->ki))
            : 0.0;
    }
    double i_term = (param->max_i > 0.0)
        ? clamp_val(param->ki * state->integral, param->max_i)
        : (param->ki * state->integral);
    double d_term = -param->kd * in->rate;
    double ff_term = (state->tick > 0u)
        ? (param->kf * ((in->target - state->prev_target) / dt))
        : 0.0;
    double total = clamp_val(p_term + i_term + d_term + ff_term, param->max_out);

    state->prev_err = err;
    state->prev_target = in->target;
    state->last_out = total;
    state->tick++;

    out->cmd_out = total;
    out->p_term = p_term;
    out->i_term = i_term;
    out->d_term = d_term;
}
"""


def wrap_formula_to_c(formula: str) -> str:
    """将简洁控制公式展开为合法、无隐藏 static 状态的 C99 Mandom_AlgoStep 源码。"""
    body = (formula or "").strip()
    if not body:
        raise ValueError("公式内容不能为空")
    if "Mandom_AlgoStep" in body:
        return body

    indented = "\n".join(("    " + line) if line.strip() else "" for line in body.splitlines())
    return (
        "/* 由 Mandom-Studio 自动从极简公式展开生成（纯 C99，无隐藏 static 状态） */\n"
        '#include "mandom_algo_api.h"\n'
        "#include <math.h>\n\n"
        "static double clamp(double v, double limit)\n"
        "{\n"
        "    if (limit <= 0.0) return v;\n"
        "    if (v > limit) return limit;\n"
        "    if (v < -limit) return -limit;\n"
        "    return v;\n"
        "}\n\n"
        "MANDOM_EXPORT void Mandom_AlgoStep(const MandomAlgoInput_t *_in,\n"
        "                                   MandomAlgoState_t *_st,\n"
        "                                   const MandomAlgoParam_t *_pm,\n"
        "                                   MandomAlgoOutput_t *_out)\n"
        "{\n"
        "    /* 1. 自动解包只读输入 */\n"
        "    const double dt            = (_in->dt > 1e-6) ? _in->dt : 0.001;\n"
        "    const double target        = _in->target;\n"
        "    const double measure       = _in->measure;\n"
        "    const double rate          = _in->rate;\n"
        "    const double prev_measure  = _in->prev_measure;\n"
        "    const double power_limit   = _in->power_limit;\n"
        "    const double power_actual  = _in->power_actual;\n"
        "    const double buffer_energy = _in->buffer_energy;\n"
        "    const double motor_rpm     = _in->motor_rpm;\n"
        "    const double vision_valid  = _in->vision_valid;\n"
        "    const double vision_age_ms = _in->vision_age_ms;\n"
        "    const double ctrl_mode     = _in->ctrl_mode;\n"
        "    (void)dt; (void)target; (void)measure; (void)rate; (void)prev_measure;\n"
        "    (void)power_limit; (void)power_actual; (void)buffer_energy; (void)motor_rpm;\n"
        "    (void)vision_valid; (void)vision_age_ms; (void)ctrl_mode;\n\n"
        "    /* 2. 自动解包可调参数 */\n"
        "    const double kp      = _pm->kp;\n"
        "    const double ki      = _pm->ki;\n"
        "    const double kd      = _pm->kd;\n"
        "    const double kf      = _pm->kf;\n"
        "    const double max_out = _pm->max_out;\n"
        "    const double max_i   = _pm->max_i;\n"
        "    const double *aux    = _pm->aux;\n"
        "    (void)kp; (void)ki; (void)kd; (void)kf; (void)max_out; (void)max_i; (void)aux;\n\n"
        "    /* 3. 自动恢复显式跨拍状态（支持 MCKP 快照） */\n"
        "    double integral        = _st->integral;\n"
        "    double prev_err        = _st->prev_err;\n"
        "    double prev_target     = _st->prev_target;\n"
        "    double filtered_target = _st->filtered_target;\n"
        "    double prev_d          = _st->prev_d;\n"
        "    double last_out        = _st->last_out;\n"
        "    double *mem            = _st->user_mem;\n"
        "    uint32_t tick          = _st->tick;\n"
        "    (void)mem; (void)tick;\n\n"
        "    double out = 0.0, p = 0.0, i = 0.0, d = 0.0;\n\n"
        "    /* === 你的控制公式 === */\n"
        f"{indented}\n"
        "    /* =================== */\n\n"
        "    /* 4. 自动写回显式状态与输出 */\n"
        "    _st->integral        = integral;\n"
        "    _st->prev_err        = prev_err;\n"
        "    _st->prev_target     = prev_target;\n"
        "    _st->filtered_target = filtered_target;\n"
        "    _st->prev_d          = prev_d;\n"
        "    _st->last_out        = (last_out != _st->last_out) ? last_out : out;\n"
        "    _st->tick++;\n"
        "    _out->cmd_out = out;\n"
        "    _out->p_term  = p;\n"
        "    _out->i_term  = i;\n"
        "    _out->d_term  = d;\n"
        "}\n"
    )
