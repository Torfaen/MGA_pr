"""只读验证游戏内部页面状态；依赖本次进程的对象发现记录，不调用截图接口。"""

import argparse
import json
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Field order is checked against live IL2CPP FieldInfo before using its offsets.
UI_FIELDS = {
    "OutgameScene": ("_eternalOutgameScenePresenter", "DEFAULT_WINDOW_STATE", "DEFAULT_SCENE_STATE"),
    "WindowPresenterBase": ("_children", "_isBusyRoot", "<WindowNodePool>k__BackingField"),
    "WindowNode": ("<BaseState>k__BackingField", "<Parent>k__BackingField", "<Root>k__BackingField", "<CanPool>k__BackingField", "<IsInitialized>k__BackingField"),
}


class SnapshotChanged(RuntimeError):
    """The UI changed during a read; a fresh sample may succeed."""


class MemoryReader:
    def __init__(self, adb, address, pid):
        self.prefix = [adb, "-s", address]
        self.pid = pid
        self.pages = {}
        self.class_descriptions = {}
        self.class_chains = {}
        self.field_layouts = {}
        self.guards = []

    def command(self, *args):
        result = subprocess.run(self.prefix + list(args), capture_output=True, timeout=10)
        if result.returncode:
            raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
        return result.stdout

    def reset(self):
        self.pages.clear()
        self.guards.clear()

    def guarded_read(self, address, size):
        value = self.read(address, size)
        self.guards.append((address, size, value))
        return value

    def guarded_pointer(self, address):
        return struct.unpack("<Q", self.guarded_read(address, 8))[0]

    def check_consistency(self):
        for address, size, _ in self.guards:
            for page in range(address // 4096 * 4096, address + size, 4096):
                self.pages.pop(page, None)
        for address, size, value in self.guards:
            if self.read(address, size) != value:
                raise SnapshotChanged("UI tree changed while sampling; retry this sample")

    def read(self, address, size):
        if address <= 0 or size < 0 or size > 4096:
            raise ValueError("invalid memory read")
        chunks = []
        while size:
            page = address // 4096 * 4096
            if page not in self.pages:
                self.pages[page] = self.command("exec-out", "dd", f"if=/proc/{self.pid}/mem", "bs=4096", f"skip={page // 4096}", "count=1")
            offset = address - page
            length = min(size, 4096 - offset)
            chunk = self.pages[page][offset:offset + length]
            if len(chunk) != length:
                raise RuntimeError("memory unavailable; rerun object discovery")
            chunks.append(chunk)
            address += length
            size -= length
        return b"".join(chunks)

    def pointer(self, address):
        return struct.unpack("<Q", self.read(address, 8))[0]

    def integer(self, address):
        return struct.unpack("<i", self.read(address, 4))[0]

    def cstring(self, address):
        data = self.read(address, 256)
        end = data.find(b"\0")
        if end < 0:
            raise ValueError("unexpected metadata string")
        return data[:end].decode("utf-8", "strict")

    def managed_string(self, address):
        if not address:
            return None
        length = self.integer(address + 16)
        if not 0 <= length <= 256:
            raise ValueError("unexpected managed string length")
        return self.read(address + 20, length * 2).decode("utf-16-le", "strict")

    def describe_class(self, address):
        # IL2CPP class metadata is stable within the validated process lifetime.
        if address in self.class_descriptions:
            return self.class_descriptions[address]
        namespace = self.cstring(self.pointer(address + 24))
        name = self.cstring(self.pointer(address + 16))
        description = {"name": name, "namespace": namespace}
        self.class_descriptions[address] = description
        return description

    def describe_object(self, address):
        if not address:
            return None
        return self.describe_class(self.pointer(address))

    def class_chain(self, klass):
        if klass not in self.class_chains:
            parents = []
            seen = set()
            current = klass
            while current and len(parents) < 24:
                if current in seen:
                    raise RuntimeError("invalid class hierarchy")
                seen.add(current)
                parents.append((current, self.describe_class(current)))
                current = self.pointer(current + 88)
            if current:
                raise RuntimeError("unexpected class hierarchy depth")
            self.class_chains[klass] = parents
        return self.class_chains[klass]

    def owner_class(self, object_address, namespace, name):
        return next((klass for klass, desc in self.class_chain(self.pointer(object_address)) if desc == {"name": name, "namespace": namespace}), None)

    def ui_field(self, object_address, owner, field):
        namespace = "Eternal.Presentation" if owner == "OutgameScene" else "Qua.UI"
        klass = self.owner_class(object_address, namespace, owner)
        if klass is None:
            raise RuntimeError(f"{owner} is missing from active UI hierarchy")
        if klass not in self.field_layouts:
            entries = self.pointer(klass + 128)
            layout = {}
            for i, expected_name in enumerate(UI_FIELDS[owner]):
                entry = entries + i * 32
                if self.cstring(self.pointer(entry)) != expected_name:
                    raise RuntimeError("UI layout changed; update field schema")
                layout[expected_name] = self.integer(entry + 24)
            self.field_layouts[klass] = layout
        return object_address + self.field_layouts[klass][field]

    def list_objects(self, address, limit=100):
        description = self.describe_object(address)
        if description is None or not description["name"].startswith("List`"):
            raise RuntimeError("invalid UI list")
        items, size, _ = struct.unpack("<Qii", self.guarded_read(address + 16, 16))
        if not 0 <= size <= limit:
            raise RuntimeError("invalid UI list length")
        capacity = self.pointer(items + 24)
        if not size <= capacity <= 10000:
            raise RuntimeError("invalid UI array capacity")
        return [self.pointer(items + 32 + i * 8) for i in range(size)]


def read_ui_tree(reader, object_address, parent=None, root=None, seen=None):
    seen = seen if seen is not None else set()
    if object_address in seen or len(seen) >= 64:
        raise RuntimeError("invalid or excessive UI tree")
    seen.add(object_address)
    root = object_address if root is None else root
    if not reader.pointer(object_address + 16):
        raise SnapshotChanged("UI object has been destroyed")
    desc = reader.describe_object(object_address)
    if desc is None or desc["namespace"] not in ("Eternal.Presentation", "Qua.UI"):
        raise RuntimeError("unexpected UI node class")
    if parent is not None:
        owner = reader.guarded_pointer(reader.ui_field(object_address, "WindowNode", "<Parent>k__BackingField"))
        if owner != parent:
            raise SnapshotChanged("UI parent changed while sampling")
    if reader.guarded_pointer(reader.ui_field(object_address, "WindowNode", "<Root>k__BackingField")) != root:
        raise SnapshotChanged("UI node belongs to a different root")
    initialized = reader.read(reader.ui_field(object_address, "WindowNode", "<IsInitialized>k__BackingField"), 1)[0]
    # The active scene root has no BaseState and keeps this flag at zero.
    if initialized not in (0, 1):
        raise RuntimeError("invalid UI initialization flag")
    if parent is not None and initialized == 0:
        raise SnapshotChanged("UI node is not initialized yet")
    node = {"name": desc["name"], "children": []}
    is_screen = reader.owner_class(object_address, "Qua.UI", "ScreenPresenterBase") is not None
    node["kind"] = "screen" if is_screen else "window"
    if reader.owner_class(object_address, "Qua.UI", "WindowPresenterBase") is not None:
        children = reader.guarded_pointer(reader.ui_field(object_address, "WindowPresenterBase", "_children"))
        node["children"] = [read_ui_tree(reader, child, object_address, root, seen) for child in reader.list_objects(children)]
    return node


def screen_paths(tree, path=None):
    path = (path or []) + [tree["name"]]
    if tree["kind"] == "screen":
        return [path]
    return [result for child in tree["children"] for result in screen_paths(child, path)]


def get_unique_instance(records, name):
    classes = next((r["classes"] for r in records if r["target"] == name), [])
    found = [(klass, instance) for klass in classes for instance in klass.get("instances", [])]
    if len(found) > 1:
        raise RuntimeError(f"multiple candidate instances for {name}; refusing to guess")
    return found[0] if found else (None, None)


def field_offsets(klass):
    return {field["name"]: field["offset"] for field in klass["fields"]}


def discovered_class(records, name):
    classes = next((r["classes"] for r in records if r["target"] == name), [])
    if len(classes) != 1:
        raise RuntimeError(f"class {name} has not been uniquely discovered")
    return classes[0]


def validate_instance(reader, klass, instance):
    address = int(instance["address"], 16)
    if reader.pointer(address) != int(klass["address"], 16):
        raise RuntimeError(f"stale object: {klass['name']}; rerun discovery")
    description = reader.describe_class(int(klass["address"], 16))
    if description != {"name": klass["name"], "namespace": klass["namespace"]}:
        raise RuntimeError("class identity changed; rerun discovery")
    return address


def read_state(reader, records):
    klass, instance = get_unique_instance(records, "EternalSceneService")
    if instance is None:
        raise RuntimeError("scene service instance has not been discovered")
    service = validate_instance(reader, klass, instance)
    offsets = field_offsets(klass)
    scene = reader.guarded_pointer(service + offsets["_activeSceneBase"])
    scene_description = reader.describe_object(scene)
    if scene_description is None or not scene_description["namespace"].startswith("Eternal."):
        raise SnapshotChanged("scene is changing or unavailable")
    state = {"scene": scene_description["name"], "screen": None, "window": None, "dialogs": None, "dialog_count": None, "transitioning": None, "scope": "scene_only"}

    presenter = None
    presenter_offsets = None
    if scene_description["name"] == "OutgameScene":
        presenter = reader.guarded_pointer(reader.ui_field(scene, "OutgameScene", "_eternalOutgameScenePresenter"))
        presenter_class = discovered_class(records, "EternalOutgameScenePresenter")
        validate_instance(reader, presenter_class, {"address": hex(presenter)})
        presenter_offsets = field_offsets(presenter_class)
        if reader.pointer(presenter + presenter_offsets["_sceneService"]) != service:
            raise RuntimeError("UI tree is not linked to the active scene service")
        tree = read_ui_tree(reader, presenter)
        paths = screen_paths(tree)
        state["screens"] = [path[-1] for path in paths]
        state["_ui_tree"] = tree
        busy = reader.read(reader.ui_field(presenter, "WindowPresenterBase", "_isBusyRoot"), 1)[0]
        if busy not in (0, 1):
            raise RuntimeError("invalid UI tree busy flag")
        state["tree_busy"] = bool(busy)
        if len(paths) == 1:
            state["screen"] = paths[0][-1]
            windows = paths[0][1:-1]
            state["window"] = windows[-1] if windows else None
            state["window_path"] = windows
            state["scope"] = "window_tree"
        elif paths:
            state["scope"] = "window_tree_ambiguous"
        # _isScreenTransitioning is a ReferenceFlag containing a GuardTypes
        # Obscured value, not a byte bool. Keep it unknown; tree_busy is read
        # separately from the actual window tree's plain boolean field.

    dialog_class, dialog_instance = get_unique_instance(records, "EternalDialogService")
    if dialog_instance is not None:
        dialog_address = hex(reader.guarded_pointer(presenter + presenter_offsets["_dialogService"])) if presenter else dialog_instance["address"]
        dialog = validate_instance(reader, dialog_class, {"address": dialog_address})
        offsets = field_offsets(dialog_class)
        if reader.pointer(dialog + 16) == 0 or reader.pointer(dialog + offsets["_sceneService"]) != service:
            raise RuntimeError("dialog service is no longer linked to the active scene service")
        count = reader.integer(dialog + offsets["_numOpenDialog"])
        if not 0 <= count <= 100:
            raise RuntimeError("invalid dialog count")
        items_list = reader.guarded_pointer(dialog + dialog_instance["dialogListOffset"])
        state["dialogs"] = [reader.describe_object(item) for item in reader.list_objects(items_list)]
        state["dialog_count"] = count
    reader.check_consistency()
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default=r"C:\Program Files\Netease\MuMu\nx_main\adb.exe")
    parser.add_argument("--address", default="127.0.0.1:16384")
    parser.add_argument("--discovery-dir", type=Path, default=ROOT / ".tmp/game-state-probe")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--tree", action="store_true", help="include the attached UI tree")
    parser.add_argument("--seconds", type=float, default=0, help="watch limit; 0 means until Ctrl+C")
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()
    if args.interval < 0.1 or args.seconds < 0:
        parser.error("interval must be >= 0.1 and seconds must be >= 0")
    discovery = json.loads((args.discovery_dir / "runtime-analysis.json").read_text(encoding="utf-8"))
    messages = json.loads((args.discovery_dir / "memory-probe.json").read_text(encoding="utf-8"))
    states = [m["payload"] for m in messages if m.get("type") == "send" and m["payload"].get("kind") == "states"]
    if len(states) != 1:
        raise RuntimeError("no successful object discovery record")
    identity = states[0].get("process")
    if identity is None or any(identity.get(key) != discovery.get(key) for key in ("pid", "start_time_ticks", "metadata_address")):
        raise RuntimeError("object discovery does not match this metadata process; rerun discovery")
    reader = MemoryReader(args.adb, args.address, discovery["pid"])
    started = time.monotonic()
    while True:
        sample_start = time.monotonic()
        reader.reset()
        actual_pid = reader.command("shell", "pidof", "com.bandainamcoent.gget_WW").decode().strip()
        if actual_pid != str(discovery["pid"]):
            raise RuntimeError("game process changed; rerun discovery")
        if "start_time_ticks" in discovery:
            actual_start = int(reader.command("shell", "cat", f"/proc/{reader.pid}/stat").decode().rsplit(")", 1)[1].split()[19])
            if actual_start != discovery["start_time_ticks"]:
                raise RuntimeError("game process identity changed; rerun discovery")
        header = reader.read(int(discovery["metadata_address"], 16), 8)
        if header != struct.pack("<II", 0xFAB11BAF, 31):
            raise RuntimeError("metadata identity changed; rerun discovery")
        try:
            state = read_state(reader, states[0]["results"])
        except SnapshotChanged as exc:
            if not args.watch:
                raise
            state = {"state": "unknown", "scope": "transition", "error": str(exc)}
        tree = state.pop("_ui_tree", None)
        if args.tree and tree:
            state["ui_tree"] = tree
        state.update(time=datetime.now().astimezone().isoformat(timespec="milliseconds"), pid=reader.pid, read_ms=round((time.monotonic() - sample_start) * 1000, 1))
        print(json.dumps(state, ensure_ascii=False), flush=True)
        if not args.watch or args.seconds and time.monotonic() - started >= args.seconds:
            break
        time.sleep(max(0, args.interval - (time.monotonic() - sample_start)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"state": "unknown", "error": str(exc)}, ensure_ascii=False), flush=True)
        sys.exit(1)
