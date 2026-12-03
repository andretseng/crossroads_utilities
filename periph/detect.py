"""detect.py: which peripheral IP types a project uses, and the adapter for one role (pwm, adc, timer, gpio).

Adapters are per peripheral IP type, not per chip (user 2026-12-03): a chip is a set of IP types, so every chip that carries the same
IP version reuses the same adapter, and all of them feed the same chip-neutral tools (firmware/, foc/).

Detection reads the project's SysConfig file (outside build folders): the `@cliArgs --device` line and its `addModule(...)` paths.
Only pwm_mcpwm, adc_adc12 (AM13E230x), timer_gptimer and gpio_ti-cortex-m (GPTIMER and MSP GPIO of AM13E230x and MSPM0) have adapters. Any other detected IP raises Unsupported with the exact IP and device;
a project without a SysConfig file or without an IP of the role gives None (nothing is claimed). Standard library only."""
from __future__ import annotations

import importlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# addModule path -> (role, IP type). Module paths seen in this workspace's .syscfg files (2026-12-03).
MODULES = {
    "/drivers/mcpwm": ("pwm", "pwm_mcpwm"),                      # AM13E230x MCPWM
    "/driverlib/epwm.js": ("pwm", "pwm_epwm"),                   # C2000 ePWM (type 1-5 / HRPWM not told apart here)
    "/drivers/epwm/epwm": ("pwm", "pwm_epwm"),                   # AM26x ePWM
    "/ti/driverlib/PWM": ("pwm", "pwm_mspm0_timer"),             # MSPM0 TIMx PWM
    "/driverlib/adc.js": ("adc", "adc_c2000"),
    "/drivers/adc/adc": ("adc", "adc_am26x"),
    "/ti/driverlib/ADC12": ("adc", "adc_mspm0_adc12"),
    "/driverlib/sdfm.js": ("sdfm", "sdfm"),
    "/drivers/soc_ctrl/v0/subModules/soc_ctrl_sdfm": ("sdfm", "sdfm"),
    "/drivers/cmpsslite": ("comparator", "cmpss_lite"),
    "/driverlib/cmpss.js": ("comparator", "cmpss"),
    "/drivers/cmpss/cmpss": ("comparator", "cmpss"),
    "/ti/driverlib/COMP": ("comparator", "comp_mspm0"),
    "/drivers/timer": ("timer", "timer_gptimer"),                 # AM13E230x TIMG (same GPTIMER IP as MSPM0)
    "/drivers/timerCapture": ("timer", "timer_gptimer"),
    "/drivers/timerCompare": ("timer", "timer_gptimer"),
    "/drivers/timerPwm": ("timer", "timer_gptimer"),
    "/ti/driverlib/TIMER": ("timer", "timer_gptimer"),            # MSPM0 / MSPM33 TIMG, TIMA
    "/ti/driverlib/CAPTURE": ("timer", "timer_gptimer"),
    "/ti/driverlib/COMPARE": ("timer", "timer_gptimer"),
    "/ti/driverlib/TIMERB": ("timer", "timer_btimer"),            # other timer IP types: detected, no adapter
    "/driverlib/cputimer.js": ("timer", "timer_c2000_cputimer"),
    "/drivers/ecap": ("ecap", "ecap"),                            # AM13E230x ECAP is its own role: it must not stand in for the timer
    "/driverlib/ecap.js": ("ecap", "ecap"),
    "/ti/driverlib/GPIO": ("gpio", "gpio_ti-cortex-m"),
}
# a timer that SysConfig does not instantiate (the firmware configures it) is still named by its interrupt / DMA event in the .syscfg
TIMER_REF = re.compile(r"(?<![A-Za-z0-9])TIM[GA]\d+(?:_\d+)?_(?:INT|GEN_EVENT\d?)\b")
# "/drivers/adc" is used by AM13 for its ADC12; the device decides.
ADAPTERS = {"pwm_mcpwm": "pwm_mcpwm.compare_adapter", "adc_adc12": "adc_adc12.adc_scale",
            "timer_gptimer": "timer_gptimer.timer_context", "gpio_ti-cortex-m": "gpio_ti-cortex-m.gpio_input"}


class Unsupported(Exception):
    pass


def linked_syscfg(project: Path) -> Path | None:
    """The .syscfg a CCS project links in its .project file (firmware/linked_resources.py); None when it links none that exists."""
    firmware = str(HERE.parent / "firmware")
    if firmware not in sys.path:
        sys.path.append(firmware)
    from linked_resources import linked_resources
    return next((Path(x["real_path"]) for x in linked_resources(Path(project)) if x["name"].endswith(".syscfg") and x.get("exists") and x.get("real_path")), None)


def syscfg_of(project: Path) -> Path | None:
    found = next(iter(sorted(x for x in Path(project).glob("**/*.syscfg")
                             if not {"Debug", "Release", "SDKDocs"} & set(x.parts) and not x.name.startswith("."))), None)
    return found or linked_syscfg(project)


def ips(project: Path) -> dict:
    """{"device", "source", role: IP type, ...} from the project's SysConfig file; {} when there is none."""
    cfg = syscfg_of(project)
    if not cfg:
        return {}
    text = cfg.read_text(errors="replace")
    m = re.search(r'@cliArgs\s+--device\s+"([^"]+)"', text)
    out = {"device": m.group(1) if m else "unknown", "source": f"{cfg.name} (@cliArgs --device, addModule)"}
    am13 = out["device"].upper().startswith("AM13")
    for path in re.findall(r'addModule\("([^"]+)"', text):
        role_ip = MODULES.get(path)
        if path == "/drivers/adc":
            role_ip = ("adc", "adc_adc12" if am13 else f"adc_unknown({out['device']})")
        if path == "/drivers/gpio":                       # the same module path on an AM26x is another IP
            role_ip = ("gpio", "gpio_ti-cortex-m" if am13 else f"gpio_unknown({out['device']})")
        if role_ip:
            out.setdefault(role_ip[0], role_ip[1])
    if "timer" not in out and TIMER_REF.search(text):
        out["timer"] = "timer_gptimer"
        out["timer_source"] = f"{cfg.name} (TIMG/TIMA interrupt or DMA event reference, no timer module)"
    return out


def adapter(project: Path, role: str):
    """The adapter module for this role, None when the project has no IP of the role (or no SysConfig file); raises Unsupported otherwise."""
    found = ips(project)
    ip = found.get(role)
    if not ip:
        return None
    if ip not in ADAPTERS:
        have = ", ".join(k for k in ADAPTERS if k.startswith(role + "_")) or "none"
        raise Unsupported(f'periph: unsupported {role} IP "{ip}" for device "{found["device"]}" (detected from {found["source"]}). '
                          f'No adapter exists for "{ip}". Supported {role} adapters: {have}. '
                          f"Nothing is claimed; add utilities/periph/{ip}/ to support this peripheral.")
    folder = str(HERE / ADAPTERS[ip].split(".")[0])
    if folder not in sys.path:
        sys.path.insert(0, folder)
    return importlib.import_module(ADAPTERS[ip].split(".")[1])
