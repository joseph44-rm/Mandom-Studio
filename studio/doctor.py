"""供启动器检查当前解释器，并在 --check 时实际运行独立 C 回放进程。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
import analysis_worker
from compiler_sandbox import BUNDLED_CC, get_compiler_info


def check_replay():
    code = """
#include "mandom_algo_api.h"
#include <math.h>
void Mandom_AlgoStep(const MandomAlgoInput_t *in, MandomAlgoState_t *state,
                     const MandomAlgoParam_t *p, MandomAlgoOutput_t *out) {
    out->p_term = p->kp * sqrt(in->target);
    out->cmd_out = out->p_term;
}
"""
    frames = [dict(timestamp_us=i*1000, target=i*i, cmd_out=2*i, p_term=2*i) for i in range(8)]
    report = analysis_worker.run_job("", "verify_replay", code, dict(
        frames=frames, sample_rate_hz=1000, robot_type=1, params=dict(kp=2, max_out=100),
        checkpoints=[]))["report"]
    if report["level"] != "pass" or report["cmd_rmse"] != 0 or report["first_divergence"] is not None:
        raise RuntimeError(report["verdict"])


def main(check, portable=False):
    print("Python", sys.version.split()[0], sys.executable)
    print("pyserial", "已就绪" if server.HAS_PYSERIAL else "未安装，仅串口录制需要")
    if portable:
        root = Path(__file__).resolve().parents[1]
        if Path(sys.executable) != root / "runtime/python.exe" or not server.HAS_PYSERIAL:
            print("包内 Python 或串口库不可用。")
            return 1
        for name in ("runtime/gcc/bin/gcc.exe", "runtime/gcc/bin/ld.exe", "runtime/gcc/bin/as.exe",
                     "studio/web/index.html", "sdk/c/mandom_algo_api.h", "samples/gimbal_crash_sample.mandom",
                     "启动工作台.bat"):
            if not (root / name).is_file():
                print("缺少文件", name)
                return 1
    compiler = get_compiler_info()
    print("内置 GCC" if compiler.get("bundled") else "本机编译器", compiler["version"])
    if compiler["available"]:
        print(compiler["path"])
    if (portable or BUNDLED_CC.parent.parent.exists()) and not compiler.get("bundled"):
        print("内置 GCC 不完整或无法启动，请重新完整解压便携包。")
        if check:
            return 1
    if check and compiler["available"]:
        try:
            check_replay()
        except Exception as exc:
            print("C 回放检查失败", exc)
            return 1
        print("C99 编译、动态库加载和 8 帧回放通过，输出 RMSE = 0")
    elif check:
        print("未找到 C 编译器，仅可使用快速调试及日志功能。")
    return 0


if __name__ == "__main__":
    sys.exit(main("--check" in sys.argv, "--portable" in sys.argv))
