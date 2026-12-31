"""Pin existing MGA AutoMAS scripts to MuMu 0 without executing game tasks."""
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup_mga_automas import AutoMAS, ROOT, write_json


def main():
    api = AutoMAS()
    scripts = api.call("/scripts/get")["data"]
    selected = {uid: script for uid, script in scripts.items()
                if script.get("Info", {}).get("Name") in
                {"SD高达", "SD高达-MFW自动托管", "SD高达-MFW自动托管-角色要求"}}
    if len(selected) != 3:
        raise RuntimeError("Expected the three existing MGA scripts; no settings were changed.")
    backup = ROOT / "backup" / ("automas-device-lock-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    write_json(backup / "scripts.json", selected)
    for uid, script in selected.items():
        name = script["Info"]["Name"]
        if name == "SD高达":
            data = {"Script": {"ScriptPath": str(ROOT / "MGA.exe"),
                                "ErrorLog": "MGA_TASK_FAILED|已放弃本次任务"},
                    "Game": {"Enabled": False}}
        else:
            emulator_id = script["Emulator"]["Id"]
            data = {"Emulator": {"Id": emulator_id, "Index": "0"},
                    "Device": {"AdbPath": "C:/Program Files/Netease/MuMu/nx_main/adb.exe",
                               "AdbAddress": "127.0.0.1:16384"}}
        api.call("/scripts/update", {"scriptId": uid, "data": data})
        actual = api.call("/scripts/get", {"scriptId": uid})["data"][uid]
        for section, values in data.items():
            for key, expected in values.items():
                if actual[section][key] != expected:
                    raise RuntimeError(f"Saved setting does not match: {name} {section}.{key}")
        print(f"Pinned and verified: {name}")
    print(f"Backup: {backup}")
    print("No game tasks were started.")


if __name__ == "__main__":
    main()
