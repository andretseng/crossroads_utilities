"""Parser for MSPM0 G/L/C and MSPM33C module register-table layouts."""
from __future__ import annotations

import re


REGISTER = re.compile(
    r"^\s*(\d+(?:\.\d+)+)\s+([\w\[\]]+)(?: Register)? \(Offset = ([0-9A-Fa-f]+)h(?: \+ formula)?\) \[Reset = ([^\]]+)\]"
)
ARRAY = re.compile(r"Offset = ([0-9A-Fa-f]+)h \+ \(([A-Za-z]) \* ([0-9A-Fa-f]+)h\); where \w = ([0-9A-Fa-f]+)h to ([0-9A-Fa-f]+)h")
REGISTER_SECTION = re.compile(r"^\s*\d+(?:\.\d+)+\s+([A-Za-z0-9_()/ -]+) Registers\s*$")
FIELD_TABLE = re.compile(r"Table\s+[\w.-]+\.\s+([\w\[\]]+)(?: Register)? Field Descriptions(?: \(continued\))?")
FIELD_HEADER = re.compile(r"^\s*Bit\s+Field\s+Type\s+Reset\s+Description\s*$")
FIELD_ROW = re.compile(r"^\s*(\d+(?:-\d+)?)\s{2,}(\S+)\s{2,}(\S+)\s{2,}(\S+)(?:\s{2,}(.*))?$")
PAGE_FOOTER_LEFT = re.compile(r"^\s*(\d{1,4})\s+.*\bSLAU\d{3}[A-Z]\b")
PAGE_FOOTER_RIGHT = re.compile(r"\bSLAU\d{3}[A-Z]\b.*\s(\d{1,4})\s*$")
NOISE = re.compile(r"Submit Document Feedback|Copyright ©|^\s*www\.ti\.com\b")
DATASHEET_SECTION = re.compile(r"Table 8-[56]\. Peripherals Summary")
DATASHEET_ROW = re.compile(r"^\s*([A-Z][A-Z0-9_()-]*)\s+(0x[0-9A-Fa-f]+)\s+(0x[0-9A-Fa-f]+)\s*$")

# Datasheet peripheral instances joined to the module names used by this TRM.
INSTANCE_MODULES = {
    "UART": "UART", "SPI": "SPI", "I2C": "I2C", "GPIO": "GPIO",
    "SYSCTL": "SYSCTL", "IOMUX": "IOMUX", "DMA": "DMA", "ADC": "ADC12",
    "WWDT": "WWDT", "DAC_OUT": "DAC12", "OPA": "OPA", "VREF": "VREF",
    "RTC": "RTC", "AES": "AES", "DEBUGSS": "DEBUGSS", "MCPUSS": "CPUSS",
    "CRC": "CRCP0", "MATHACL": "MATHACL", "TRNG": "TRNG", "CAN-FD": "MCAN",
    "WUC": "WUC",
}

# Names explicitly supported by the L-series TRM's module chapters. Unlisted
# datasheet peripherals stay unmapped rather than inheriting a guessed alias.
L_INSTANCE_MODULES = {
    "UART": "UART", "SPI": "SPI", "I2C": "I2C", "GPIO": "GPIO",
    "SYSCTL": "SYSCTL", "IOMUX": "IOMUX", "DMA": "DMA", "ADC": "ADC12",
    "WWDT": "WWDT", "VREF": "VREF", "RTC_A": "RTC", "AESADV": "AESADV",
    "DEBUGSS": "DEBUGSS", "MCPUSS": "CPUSS", "CRC": "CRCP0",
    "TRNG": "TRNG", "WUC": "WUC", "LCD": "LCD", "COMP": "COMP0",
}

C_INSTANCE_MODULES = {
    "ADC0": "ADC12", "COMP0": "COMP0", "CPUSS": "CPUSS", "CRC": "CRCP0",
    "DEBUGSS": "DEBUGSS", "DMA": "DMA", "FACTORYREGION": "FACTORYREGION",
    "FLASHCTL": "FLASHCTL", "GPIO": "GPIO", "I2C": "I2C", "IOMUX": "IOMUX",
    "LFSS": "LFSS", "RTC_B": "RTC", "SPI": "SPI", "SYSCTL": "SYSCTL",
    "UART": "UART", "VREF": "VREF", "WUC": "WUC", "WWDT": "WWDT",
}


def _module(section: str) -> str:
    name = section.strip()
    if name.startswith("ADC_LITE_RESULT_REGS"):
        return "ADC_LITE_RESULT_REGS"
    if name.startswith("ADC_LITE_REGS"):
        return "ADC_LITE_REGS"
    if name.startswith("SYSCTL"):
        return "SYSCTL"
    if name.startswith("ADC"):
        return "ADC12"
    if name.startswith("OA"):
        return "OPA"
    if name == "TIMx":
        return "TIMx"
    if name.startswith("UNICOMM"):
        return name
    return name.split()[0]


def parse(text: str, doc: str) -> list[dict]:
    """Return module-level registers; instances are intentionally joined separately."""
    registers: list[dict] = []
    current = None
    module = ""
    page = 0
    pending_pages: list[dict] = []
    in_fields = False
    description_column = 0
    description_done = False
    for raw in text.splitlines():
        line = raw.replace("\f", "")
        footer = PAGE_FOOTER_LEFT.search(line) or PAGE_FOOTER_RIGHT.search(line)
        if footer:
            page = int(footer.group(1))
            for reg in pending_pages:
                reg["page"] = page
            pending_pages.clear()
            continue
        if NOISE.search(line):
            continue
        section = REGISTER_SECTION.match(line)
        if section:
            module = _module(section.group(1))
            in_fields = False
            continue
        match = REGISTER.match(line)
        if match:
            _, name, offset, reset = match.groups()
            current = {"doc": doc, "page": None, "module": module, "register": name,
                       "base_name": re.sub(r"_[a-z]$", "", name), "array": None,
                       "offset": int(offset, 16), "reset": reset.rstrip("hH"),
                       "description": "", "fields": [], "instances": []}
            registers.append(current)
            pending_pages.append(current)
            in_fields = False
            description_column = 0
            description_done = False
            continue
        if current is None:
            continue
        array = ARRAY.search(line)
        if array and current["array"] is None:
            _, _, stride, first, last = array.groups()
            current["array"] = {"stride": int(stride, 16), "first": int(first, 16), "last": int(last, 16)}
            continue
        table = FIELD_TABLE.search(line)
        if table:
            in_fields = table.group(1) == current["register"]
            description_column = 0
            continue
        if FIELD_HEADER.match(line) and in_fields:
            description_column = line.index("Description")
            continue
        if in_fields:
            row = FIELD_ROW.match(line)
            if row and description_column:
                bits, field_name, access, reset, desc = row.groups()
                current["fields"].append({"bits": bits.replace("-", ":"), "name": field_name,
                                          "type": access, "reset": reset,
                                          "description": (desc or "").strip()})
                continue
            if current["fields"] and line.strip() and len(line) - len(line.lstrip()) >= description_column - 2:
                last_field = current["fields"][-1]
                last_field["description"] = (last_field["description"] + " " + line.strip()).strip()
                continue
            if line.lstrip().startswith(("Figure", "Table")) or re.match(r"^\s*\d+(?:\.\d+)+\s+", line):
                in_fields = False
            continue
        if line.lstrip().startswith("Figure"):
            description_done = True
            continue
        if line.lstrip().startswith("Table") or "Return to the Summary Table" in line:
            continue
        if line.strip() and not current["fields"] and not description_done:
            current["description"] = (current["description"] + " " + line.strip()).strip()
    for reg in pending_pages:
        reg["page"] = page or None
    return registers


def parse_datasheet(text: str) -> list[dict]:
    """Read instance/base/size rows from MSPM0G3507 datasheet Table 8-6."""
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if DATASHEET_SECTION.search(line)]
    if not starts:
        return []
    rows = []
    active = False
    for line in lines[starts[0]:]:
        if "PERIPHERAL NAME" in line.upper() and "BASE ADDRESS" in line.upper():
            active = True
            continue
        if active:
            match = DATASHEET_ROW.match(line)
            if match:
                name, address, size = match.groups()
                rows.append({"name": name, "address": int(address, 16), "size": int(size, 16)})
            elif line.strip().startswith("(1)    Aliased region") or "Table 8-7." in line:
                break
            elif "Submit Document Feedback" in line or "Copyright ©" in line or "Product Folder Links" in line:
                continue
    return rows


def module_for_instance(name: str) -> str | None:
    if name.startswith(("TIMG", "TIMA")):
        return "TIMx"
    if re.fullmatch(r"COMP[0-9]+", name):
        return "COMP0"
    for prefix, module in INSTANCE_MODULES.items():
        if name.startswith(prefix):
            return module
    return None


def module_for_l_instance(name: str) -> str | None:
    if name.startswith("TIMG"):
        return "TIMx"
    if name == "ADC0(1)":
        return "ADC12"
    for prefix, module in L_INSTANCE_MODULES.items():
        if name.startswith(prefix):
            return module
    return None


def join_instances(registers: list[dict], instances: list[dict]) -> tuple[list[dict], list[str]]:
    by_module: dict[str, list[dict]] = {}
    for instance in instances:
        module = module_for_instance(instance["name"])
        if module:
            by_module.setdefault(module, []).append({"name": instance["name"], "address": instance["address"]})
    for register in registers:
        register["instances"] = list(by_module.get(register["module"], []))
    unmapped = sorted({i["name"] for i in instances if module_for_instance(i["name"]) is None})
    return registers, unmapped


def join_l_instances(registers: list[dict], instances: list[dict]) -> tuple[list[dict], list[str]]:
    by_module: dict[str, list[dict]] = {}
    for instance in instances:
        module = module_for_l_instance(instance["name"])
        if module:
            item = {"name": instance["name"], "address": instance["address"]}
            if module == "TIMx":
                item["verification"] = "unverified per instance"
            by_module.setdefault(module, []).append(item)
    for register in registers:
        register["instances"] = list(by_module.get(register["module"], []))
    unmapped = sorted({i["name"] for i in instances if module_for_l_instance(i["name"]) is None})
    return registers, unmapped


def parse_sdk_header(text: str) -> list[dict]:
    """Extract literal peripheral base macros from one MSPM0 SDK device header."""
    return [{"name": name, "address": int(address, 16)}
            for name, address in re.findall(r"^#define\s+(\w+)_BASE\s+\(?\s*(0x[0-9A-Fa-f]+)", text, re.M)]


def module_for_c_instance(name: str) -> str | None:
    if name == "ADC0_PERIPHERALREGIONSVT":
        return None
    if name.startswith(("TIMG", "TIMA")):
        return "TIMx"
    for prefix, module in C_INSTANCE_MODULES.items():
        if name.startswith(prefix):
            return module
    return None


def join_c_instances(registers: list[dict], instances: list[dict]) -> tuple[list[dict], list[str]]:
    by_module: dict[str, list[dict]] = {}
    for instance in instances:
        module = module_for_c_instance(instance["name"])
        if module:
            item = {"name": instance["name"], "address": instance["address"]}
            if module == "TIMx":
                item["verification"] = "unverified per instance"
            by_module.setdefault(module, []).append(item)
    for register in registers:
        register["instances"] = list(by_module.get(register["module"], []))
    unmapped = sorted({i["name"] for i in instances if module_for_c_instance(i["name"]) is None})
    return registers, unmapped


def parse_mspm33c_header(text: str) -> list[dict]:
    """Read paired non-secure and secure base macros from the MSPM33C SDK header."""
    instances: dict[str, dict] = {}
    for name, secure, address in re.findall(
            r"^#define\s+(\w+)_BASE(_S)?\s+\(?\s*(0x[0-9A-Fa-f]+)", text, re.M):
        item = instances.setdefault(name, {"name": name})
        item["address_secure" if secure else "address"] = int(address, 16)
    return list(instances.values())


def module_for_mspm33c_instance(name: str) -> str | None:
    if name.startswith(("ADC0_ADC_LITE_RESULT_REGS", "ADC1_ADC_LITE_RESULT_REGS")):
        return "ADC_LITE_RESULT_REGS"
    if name.startswith(("ADC0_ADC_LITE_REGS", "ADC1_ADC_LITE_REGS")):
        return "ADC_LITE_REGS"
    if name.startswith(("TIMA", "TIMG")):
        return "TIMx"
    if name.startswith("UC"):
        if name.endswith("_UART"):
            return "UNICOMMUART"
        if name.endswith("_I2CC"):
            return "UNICOMMI2CC"
        if name.endswith("_I2CT"):
            return "UNICOMMI2CT"
        if name.endswith("_SPI"):
            return "UNICOMMSPI"
        if re.fullmatch(r"UC\d+(?:_\d+)?", name):
            return "UNICOMM"
        return None
    if name.startswith("CANFD"):
        return "MCAN"
    if name.startswith("COMP"):
        return "COMP"
    if name.startswith("DMA"):
        return "DMA"
    if name.startswith("I2S"):
        return "I2S"
    if name.startswith("SPG"):
        return "SPGSS"
    direct = {
        "TRNG": "TRNG", "WWDT0": "WWDT", "CRCP0": "CRCP0", "LFSS": "LFSS",
        "RTC_A": "RTC", "GPIOA": "GPIO", "GPIOB": "GPIO", "GPIOC": "GPIO",
        "DEBUGSS": "DEBUGSS", "AESADV": "AESADV", "WUC": "WUC",
        "KEYSTORECTL": "KEYSTORECTL", "IOMUX": "IOMUX", "QSPI": "QSPI",
        "SYSCTL": "SYSCTL", "GSC": "GSC", "FACTORYREGION": "FACTORYREGION",
        "EAM": "EAM", "MEMCFG": "memcfg", "PKA": "PKA", "VREF": "VREF",
        "FRI": "FRI", "SHAW": "SHA",
    }
    return direct.get(name)


def join_mspm33c_instances(registers: list[dict], instances: list[dict]) -> tuple[list[dict], list[str]]:
    by_module: dict[str, list[dict]] = {}
    for instance in instances:
        module = module_for_mspm33c_instance(instance["name"])
        if module:
            item = {k: v for k, v in instance.items() if k in ("name", "address", "address_secure")}
            if module == "TIMx":
                item["verification"] = "unverified per instance"
            by_module.setdefault(module, []).append(item)
    for register in registers:
        register["instances"] = list(by_module.get(register["module"], []))
    unmapped = sorted({i["name"] for i in instances if module_for_mspm33c_instance(i["name"]) is None})
    return registers, unmapped
