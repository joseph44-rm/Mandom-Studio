"""Compile SDK translation units and instantiate Lite, without board libraries or linking."""
from pathlib import Path
import subprocess
import tempfile

SDK = Path(__file__).resolve().parents[1] / "sdk/c"
LITE = """#include "mandom_lite.h"
MANDOM_LITE_DEF(probe, 16, 100, 1000)
int exercise(uint32_t us, const float *v, MandomLiteWriteFn_t send, void *ctx)
{
    probe_Push(us, v, 0);
    probe_Freeze();
    if (!probe_IsFrozen()) return 0;
    int result = probe_DumpV2(send, ctx, "arm", NULL, NULL, NULL);
    if (!result) result = probe_DumpCSV(send, ctx, NULL);
    probe_Reset();
    return result;
}
"""


def main():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        lite = root / "lite.c"
        lite.write_text(LITE, encoding="utf8")
        for cpu in ("cortex-m4", "cortex-m7"):
            for enabled in (0, 1):
                for path in [*sorted(SDK.glob("*.c")), lite]:
                    print(cpu, enabled, path.name, flush=True)
                    subprocess.run(["arm-none-eabi-gcc", "-std=c99", "-Wall", "-Wextra",
                                    "-Werror", "-Os", "-mthumb", f"-mcpu={cpu}",
                                    f"-DMANDOM_ENABLE={enabled}", f"-I{SDK}",
                                    "-c", path, "-o", root / "check.o"], check=True)


if __name__ == "__main__":
    main()
