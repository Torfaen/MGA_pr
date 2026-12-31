"""Create MGA MFW hosting through AUTO-MAS's local API, without running tasks."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
STATE_PATH = ROOT / "config/automas-mga-mfw-state.json"
PLAN_PATH = ROOT / "config/automas-mga-mfw-plan.json"
EXPORT_PATH = ROOT / "config/automas-mga-mfw-script.json"
SCRIPT_NAME = "SD高达-MFW自动托管"
DAILY_NAME = "全套日常"
SMOKE_NAME = "启动检查"
SMOKE_TASKS = ("自动修补", "启动加速器", "启动游戏", "游戏唤醒")


def read_json(path: Path):
    return json.loads(path.read_text("utf-8-sig"))


def write_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=4) + "\n", "utf-8")


class AutoMAS:
    def __init__(self, port=36163):
        self.base = f"http://127.0.0.1:{port}/api"
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, route, payload=None, timeout=60):
        request = urllib.request.Request(
            self.base + route,
            data=json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{route}: HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}") from exc
        if result.get("code", 200) != 200 or result.get("status") == "error":
            raise RuntimeError(f"{route}: {result.get('message', '请求失败')}")
        return result


def make_plan(api, emulator_id, emulator_index):
    preview = api.call("/scripts/maafw/preview", {"path": str(ROOT)})["data"]
    profiles = [read_json(path) for path in (ROOT / "config/instances").glob("*.json")]
    daily = next((profile for profile in profiles if profile.get("InstanceName") == DAILY_NAME), None)
    if daily is None:
        raise RuntimeError("找不到全套日常配置")
    tasks = [task for task in daily["TaskItems"] if task.get("default_check")]
    if not tasks:
        raise RuntimeError("全套日常没有勾选任务")
    if tuple(task["name"] for task in tasks[:len(SMOKE_TASKS)]) != SMOKE_TASKS:
        raise RuntimeError("全套日常应依次以" + "、".join(SMOKE_TASKS) + "开头")
    emulators = api.call("/emulator/get")["data"]
    if emulator_id:
        if emulator_id not in emulators:
            raise RuntimeError(f"AutoMAS 中没有模拟器 {emulator_id}")
    else:
        matches = [uid for uid, item in emulators.items() if item.get("Info", {}).get("Type") == "mumu"]
        if len(matches) != 1:
            raise RuntimeError("请使用 --emulator-id 指定 AutoMAS 中已登记的 MuMu")
        emulator_id = matches[0]
    controller = daily.get("CurrentControllerName", "安卓端")
    resource = daily.get("Resource", "国际服")
    if controller not in {item["name"] for item in preview["controllers"]}:
        raise RuntimeError(f"项目没有控制器 {controller}")
    if resource not in {item["name"] for item in preview["resources"]}:
        raise RuntimeError(f"项目没有资源 {resource}")
    interface = read_json(ROOT / "interface.json")
    accelerator = next(task for task in tasks if task["name"] == "启动加速器")
    accelerator_option = next(option for option in accelerator.get("option", [])
                              if option["name"] == "加速器类型")
    cases = interface["option"]["加速器类型"]["cases"]
    selected = cases[accelerator_option.get("index", 0)]
    launch_component = selected["pipeline_override"]["启动加速器执行"]["action"]["param"]["package"]
    startup_package = launch_component.split("/", 1)[0]
    plan = {
        "script": {
            "Info": {"Name": SCRIPT_NAME, "ProjectLabel": "MGA", "Path": str(ROOT),
                     "Controller": controller, "Resource": resource},
            "Emulator": {"Id": emulator_id, "Index": emulator_index},
            "Game": {"PackageName": startup_package, "LaunchMode": "AttachOnly"},
            "Update": {"AutoUpdateMode": "Off", "IfAutoUpdate": False},
            "Run": {"ProxyTimesLimit": 0, "RunTimesLimit": 3, "RunTimeLimit": 120},
            "Selection": {"Controller": json.dumps([controller], ensure_ascii=False),
                          "Resource": json.dumps([resource], ensure_ascii=False),
                          "Tasks": json.dumps(list(dict.fromkeys(task["name"] for task in tasks)), ensure_ascii=False)},
        },
        "source_profile": DAILY_NAME,
        "source_instance": "mfaa:" + next(path.stem for path in (ROOT / "config/instances").glob("*.json")
                                        if read_json(path).get("InstanceName") == DAILY_NAME),
        "task_names": [task["name"] for task in tasks],
        "smoke_tasks": list(SMOKE_TASKS),
        "note": "模拟器由 MAS 启动并拉起所选加速器；随后按原配置启动游戏和执行日常。",
    }
    write_json(PLAN_PATH, plan)
    return plan


def snapshot(config):
    raw = config["Task"]["TaskSnapshot"]
    return json.loads(raw) if isinstance(raw, str) else raw


def task_name(task_id):
    return task_id.split("__MAS_DUP__", 1)[0]


def prepend_repair(config):
    """Migrate existing task snapshots while preserving duplicate tasks and options."""
    saved = deepcopy(snapshot(config))
    if not saved or not saved.get("taskOrder"):
        return None
    order = saved["taskOrder"]
    if order[0] == "自动修补" and "自动修补" in saved["taskChecked"]:
        return None
    saved["taskOrder"] = ["自动修补", *(name for name in order if name != "自动修补")]
    saved["taskChecked"].setdefault("自动修补", True)
    return saved


def export_script(api, script_id):
    scripts = api.call("/scripts/get", {"scriptId": script_id})
    users = api.call("/scripts/user/get", {"scriptId": script_id})
    script = deepcopy(scripts["data"][script_id])
    script["SubConfigsInfo"] = {"UserData": {"instances": users["index"], **users["data"]}}
    export = {"instances": [{"uid": script_id, "type": "MaaFWConfig"}], script_id: script}
    write_json(EXPORT_PATH, export)
    return users["data"]


def apply_plan(api, plan, refresh):
    scripts = api.call("/scripts/get")
    state = read_json(STATE_PATH) if STATE_PATH.exists() else {}
    script_id = state.get("script_id")
    if script_id and script_id not in scripts["data"]:
        script_id = None
        state = {}
    if not script_id:
        matches = [uid for uid, item in scripts["data"].items()
                   if item.get("Info", {}).get("Name") == SCRIPT_NAME]
        if matches:
            raise RuntimeError("存在同名托管，但没有本工具的状态记录；请先改名，避免覆盖已有配置")
        print("创建 MFW 托管...", flush=True)
        script_id = api.call("/scripts/add", {"type": "MaaFW"})["scriptId"]
        state = {"script_id": script_id, "created_at": datetime.now().isoformat(timespec="seconds")}
        write_json(STATE_PATH, state)
    elif script_id in scripts["data"]:
        export_script(api, script_id)
        backup = ROOT / "backup/automas" / datetime.now().strftime("%Y%m%d-%H%M%S")
        write_json(backup / "script.json", read_json(EXPORT_PATH))
    api.call("/scripts/update", {"scriptId": script_id, "data": plan["script"]})
    if not state.get("imported") or refresh:
        print("导入项目副本（可能需要几分钟）...", flush=True)
        result = api.call("/scripts/maafw/embedded/reimport",
                          {"scriptId": script_id, "sourcePath": str(ROOT)}, timeout=900)
        view_interface = Path(result["data"]["copyPath"]) / "interface.json"
        if read_json(view_interface) != read_json(ROOT / "interface.json"):
            raise RuntimeError("AutoMAS 运行副本仍使用旧 interface。请递增 dev interface.json 的 version 后重新导入；同版本内容不会替换组当前版本。")
        state["imported"] = True
        write_json(STATE_PATH, state)
        print(result.get("message", "项目导入完成"), flush=True)
    users = api.call("/scripts/user/get", {"scriptId": script_id})["data"]
    daily_id = state.get("daily_user_id")
    if daily_id not in users:
        print("转换全套日常的任务及选项...", flush=True)
        result = api.call("/scripts/maafw/shell-instances/import",
                          {"scriptId": script_id, "instanceIds": [plan["source_instance"]]})
        item = result["data"][0]
        if not item["success"]:
            raise RuntimeError(item.get("error", "任务配置导入失败"))
        if item["skipped"]:
            write_json(ROOT / "config/automas-mga-import-warnings.json", item["skipped"])
            print("导入提示:", "；".join(item["skipped"]), flush=True)
        daily_id = item["userId"]
        state["daily_user_id"] = daily_id
        write_json(STATE_PATH, state)
    users = api.call("/scripts/user/get", {"scriptId": script_id})["data"]
    daily = users[daily_id]
    for uid in (daily_id, state.get("smoke_user_id")):
        if uid in users:
            saved = prepend_repair(users[uid])
            if saved is not None:
                raw = json.dumps(saved, ensure_ascii=False)
                api.call("/scripts/user/update", {"scriptId": script_id, "userId": uid,
                         "data": {"Task": {"TaskSnapshot": raw}}})
                users[uid]["Task"]["TaskSnapshot"] = raw
    daily_snapshot = snapshot(daily)
    enabled = [task_name(ident) for ident in daily_snapshot["taskOrder"]
               if daily_snapshot["taskChecked"].get(ident)]
    if enabled != plan["task_names"]:
        raise RuntimeError(f"导入任务的顺序或数量不一致: {enabled}")
    smoke_id = state.get("smoke_user_id")
    if smoke_id not in users:
        smoke_id = api.call("/scripts/user/add", {"scriptId": script_id})["userId"]
        state["smoke_user_id"] = smoke_id
        write_json(STATE_PATH, state)
    if smoke_id not in users or not snapshot(users[smoke_id]):
        smoke_snapshot = deepcopy(daily_snapshot)
        smoke_snapshot["taskOrder"] = [ident for ident in daily_snapshot["taskOrder"]
                                       if task_name(ident) in SMOKE_TASKS]
        smoke_snapshot["taskChecked"] = {ident: True for ident in smoke_snapshot["taskOrder"]}
        smoke_snapshot["taskOptions"] = {ident: value for ident, value in daily_snapshot["taskOptions"].items()
                                         if ident in smoke_snapshot["taskOrder"]}
        api.call("/scripts/user/update", {"scriptId": script_id, "userId": smoke_id, "data": {
            "Info": {"Name": SMOKE_NAME, "Status": False, "Controller": plan["script"]["Info"]["Controller"],
                     "Resource": plan["script"]["Info"]["Resource"],
                     "Notes": "首次试跑时只启用本用户；仅启动加速器、游戏并进入主页面。"},
            "Task": {"SelectedPreset": daily.get("Task", {}).get("SelectedPreset", ""),
                     "TaskSnapshot": json.dumps(smoke_snapshot, ensure_ascii=False)},
        }})
    print("检查并准备 MaaFramework 和 Agent 运行环境...", flush=True)
    environment = api.call("/scripts/maafw/agent-env/prepare", {"scriptId": script_id}, timeout=900)
    write_json(ROOT / "config/automas-mga-environment.json", environment)
    users = export_script(api, script_id)
    actual = api.call("/scripts/get", {"scriptId": script_id})["data"][script_id]
    assert actual["Emulator"]["Id"] == plan["script"]["Emulator"]["Id"]
    assert actual["Emulator"]["Index"] == plan["script"]["Emulator"]["Index"]
    assert actual["Update"]["AutoUpdateMode"] == "Off"
    assert json.loads(actual["Selection"]["Controller"]) == [plan["script"]["Info"]["Controller"]]
    assert json.loads(actual["Selection"]["Resource"]) == [plan["script"]["Info"]["Resource"]]
    assert actual["Game"]["PackageName"] == plan["script"]["Game"]["PackageName"]
    assert users[smoke_id]["Info"]["Status"] is False
    assert len(snapshot(users[smoke_id])["taskOrder"]) == len(SMOKE_TASKS)
    state["status"] = "configured_and_environment_prepared"
    write_json(STATE_PATH, state)
    print(f"完成: {SCRIPT_NAME}，全套日常 {len(enabled)} 个任务，启动检查 {len(SMOKE_TASKS)} 个任务")
    print(f"导入文件: {EXPORT_PATH}")
    print("未启动游戏任务，也未设置定时队列。")


def main():
    parser = argparse.ArgumentParser(description="配置 MGA 的 AUTO-MAS MFW 托管")
    parser.add_argument("--apply", action="store_true", help="在正在运行的 AUTO-MAS 中创建托管")
    parser.add_argument("--refresh", action="store_true", help="重新导入当前 MGA 项目副本")
    parser.add_argument("--port", type=int, default=36163)
    parser.add_argument("--emulator-id", default="")
    parser.add_argument("--emulator-index", default="0")
    args = parser.parse_args()
    api = AutoMAS(args.port)
    plan = make_plan(api, args.emulator_id, args.emulator_index)
    print(f"已校验 MGA interface；全套日常 {len(plan['task_names'])} 个任务")
    print(f"方案: {PLAN_PATH}")
    if args.apply:
        apply_plan(api, plan, args.refresh)
    else:
        print("预览完成。加 --apply 创建托管；加 --refresh 同步代码和资源更新。")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, AssertionError) as exc:
        print(f"配置失败: {exc}", file=sys.stderr)
        raise SystemExit(1)
