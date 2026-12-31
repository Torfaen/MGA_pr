"""大师联盟决策；不依赖 Maa，也不执行点击。

决策先写入候选会话；Pipeline 执行点击后提交，点击结果不明也保留账目。
截图或识别失败不会再次消耗同一场挑战或同一次刷新。重启任务创建新会话。
"""

from dataclasses import dataclass, field


CHALLENGE_ORDER = (2, 1, 3, 0, 4)


@dataclass(frozen=True)
class Opponent:
    points: int | None
    victory: bool = False
    defeat: bool = False

    @property
    def unchallenged(self):
        return self.points == 0 and not self.victory and not self.defeat


@dataclass(frozen=True)
class Page:
    opponents: tuple[Opponent, ...]
    remaining: int | None = None

    @property
    def consistent(self):
        return (
            len(self.opponents) == 5
            and (self.remaining is None or 0 <= self.remaining <= 5)
            and all(
                (o.points is None or o.points >= 0) and not (o.victory and o.defeat)
                for o in self.opponents
            )
        )


@dataclass(frozen=True)
class Choice:
    action: str
    target: int = -1
    message: str = ""


def choose(page: Page, retry_defeated: bool) -> Choice:
    if not page.consistent:
        return Choice("wait", message="对手状态矛盾，等待重新识别")
    if all(o.victory for o in page.opponents):
        return Choice("done", message="五名对手均已胜利，本轮完成")
    for index in CHALLENGE_ORDER:
        if page.opponents[index].unchallenged:
            return Choice("select", index)
    if any(o.points is None and not (o.victory or o.defeat) for o in page.opponents):
        return Choice("wait", message="仍有对手状态未知，继续读取")
    if not retry_defeated:
        return Choice("done", message="五名对手均已挑战，未启用刷新，任务完成")
    if page.remaining is None:
        return Choice("wait", message="变更次数未知，继续读取")
    if page.remaining == 0:
        return Choice("done", message="变更次数已耗尽，不购买次数")
    for index in CHALLENGE_ORDER:
        if page.opponents[index].defeat:
            return Choice("refresh", index)
    return Choice("done", message="没有已确认败北的可刷新对手")


@dataclass(frozen=True)
class View:
    kind: str = "unknown"
    controls: frozenset[str] = frozenset()
    page: Page | None = None
    remaining: int | None = None
    discard_points: int | None = None


@dataclass(frozen=True)
class Command:
    action: str
    target: int = -1
    message: str = ""


@dataclass
class LeagueSession:
    retry_defeated: bool = False
    auto_formation: bool = False
    phase: str = "reading"
    target: int = -1
    attempted: set[int] = field(default_factory=set)
    previous: tuple | None = None
    skip_sent: bool = False
    download_sent: bool = False
    return_sent: bool = False
    continue_pages: int = 0
    settle_frames: int = 0
    formation_stage: str = field(init=False)
    empty_sent: bool = False
    boost_sent: bool = False
    last_message: str = "等待可识别的大师联盟页面"

    def __post_init__(self):
        self.formation_stage = "pending" if self.auto_formation else "done"

    def _ready(self, key):
        stable = self.previous == key
        self.previous = key
        return stable

    def _command(self, action, target=-1, message=""):
        self.previous = None
        self.last_message = message or action
        return Command(action, target, self.last_message)

    def step(self, view: View) -> Command | None:
        controls = view.controls
        if view.kind != "download":
            self.download_sent = False
        if view.kind == "download":
            self.previous = None
            if not self.download_sent and "download" in controls:
                self.download_sent = True
                return self._command("download", message="已确认关卡数据下载，等待弹窗消失；保留当前挑战记录")
            self.last_message = "等待下载弹窗消失，不重复确认下载" if self.download_sent else "下载弹窗已识别，等待下载按钮就绪"
            return None
        if view.kind != "boost":
            self.boost_sent = False
        if view.kind == "boost":
            self.previous = None
            if not self.boost_sent and "dismiss_boost" in controls:
                self.boost_sent = True
                return self._command("dismiss_boost", message="关闭关卡情报，重新读取对手")
            return None
        if view.kind == "result":
            self.phase = "returning"
            if "return" in controls:
                self.return_sent = True
                return self._command("return", message="已确认结算，返回对手列表")
            return None
        if view.kind == "continue":
            self.previous = None
            self.phase = "returning"
            if self.continue_pages < 3 and "continue" in controls:
                self.continue_pages += 1
                return self._command("continue", message=f"处理继续提示 {self.continue_pages}/3")
            self.last_message = "已处理三页继续提示，等待人工确认；任务仍保留"
            return None
        if self.phase == "opening_refresh" and view.kind == "refresh_dialog":
            self.previous = None
            if view.remaining == 0:
                return self._command("done", message="变更次数已耗尽，不购买次数")
            if (
                view.remaining is not None and 1 <= view.remaining <= 5
                and view.discard_points is not None and view.discard_points >= 0
                and "confirm_refresh" in controls
            ):
                self.phase = "refreshing"
                return self._command("confirm_refresh", message="已发送刷新，等待目标积分清零；不重复刷新")
            self.last_message = "刷新弹窗数字未知，继续等待"
            return None
        if self.phase == "reading" and view.kind == "preparation":
            self.previous = None
            if "back" in controls:
                return self._command("back_to_opponents", message="当前会话没有准备阶段记录，先返回对手列表重新选人")
            self.last_message = "准备页缺少已确认的目标，等待返回按钮，不直接挑战"
            return None
        if self.phase == "preparing" and view.kind == "preparation":
            self.previous = None
            if view.remaining == 0:
                return self._command("done", message="挑战次数已耗尽，不购买次数")
            if view.remaining is not None and 1 <= view.remaining <= 5 and "challenge" in controls:
                self.phase = "fighting"
                self.attempted.add(self.target)
                self.skip_sent = self.return_sent = False
                self.continue_pages = self.settle_frames = 0
                return self._command("challenge", message="已发送挑战，保留记录直到结果确认")
            self.last_message = "挑战次数或挑战按钮未可靠识别，继续等待"
            return None
        if self.phase == "reading" and view.kind == "battle" and "skip" in controls:
            # 重建会话时可能已有战斗在进行，不能再次选择或挑战。
            # 目标尚不明确，直接等待结算/列表，避免访问未知目标的下标。
            self.phase = "returning"
            self.skip_sent = True
            return self._command("skip", message="接续已开始的战斗，点击 SKIP 后等待结算")
        if self.phase in ("fighting", "returning") and view.kind == "battle":
            if "skip" not in controls:
                self.previous = None
                return None
            if not self.skip_sent or self._ready(("skip_still_visible", self.phase)):
                message = "SKIP 仍然可见，重新识别后重试跳过" if self.skip_sent else "点击 SKIP，等待结算"
                self.skip_sent = True
                return self._command("skip", message=message)
            return None
        if view.kind == "opponents" and view.page is not None:
            page = view.page
            if not page.consistent:
                self.previous = None
                return None
            if self.formation_stage != "done":
                if self.formation_stage == "pending" and "back" in controls:
                    return self._command("back", message="返回联盟页进行自动编制")
                return None
            if self.phase == "opening_refresh":
                key = (self.phase, self.target, page.opponents[self.target].defeat)
                if self._ready(key) and page.opponents[self.target].defeat and f"refresh_{self.target}" in controls:
                    return self._command("refresh", self.target, "重新打开败北对手的变更弹窗，尚未发送刷新确认")
                return None
            if self.phase in ("selecting", "preparing", "refreshing"):
                if not 0 <= self.target < 5:
                    return None
                ready = page.opponents[self.target].unchallenged
                key = (self.phase, self.target, ready)
            elif self.phase == "fighting":
                opponent = page.opponents[self.target]
                ready = opponent.victory or opponent.defeat or (opponent.points is not None and opponent.points > 0)
                key = (self.phase, self.target, opponent.victory, opponent.defeat, ready)
            elif self.phase == "returning":
                key = (self.phase, all(o.unchallenged for o in page.opponents))
            else:
                choice = choose(page, self.retry_defeated)
                key = (self.phase, choice.action, choice.target, choice.message)
            if not self._ready(key):
                return None
            if self.phase == "refreshing":
                if not ready:
                    self.last_message = "刷新尚未确认，保留消费记录，不重发"
                    return None
                self.attempted.discard(self.target)
                self.phase = "selecting"
                return self._command("select", self.target, "刷新清零已确认，重新选择该对手")
            if self.phase == "selecting":
                if ready and "battle" in controls:
                    self.phase = "preparing"
                    return self._command("battle", message="进入对战准备")
                return None
            if self.phase == "preparing":
                # 对战按钮可能未收到点击；这是非消费导航，可重新识别后再点。
                if ready and "battle" in controls:
                    return self._command("battle", message="重新进入已选择对手的准备页")
                return None
            if self.phase == "fighting":
                if not ready:
                    self.last_message = "挑战结果尚未同步，不重复挑战"
                    return None
                self.phase = "returning"
            if self.phase == "returning":
                if self.continue_pages and all(o.unchallenged for o in page.opponents):
                    self.attempted.clear()
                    self.target = -1
                self.phase = "reading"
            choice = choose(page, self.retry_defeated)
            self.last_message = choice.message or "正在确认下一名对手"
            if choice.action == "wait":
                return None
            if choice.action == "done":
                # 允许延迟出现的晋级转场；首次从已完成列表启动则直接结束。
                if self.return_sent and self.settle_frames < 10:
                    self.settle_frames += 1
                    return None
                return self._command("done", message=choice.message)
            if choice.action == "select" and choice.target in self.attempted:
                candidates = [i for i in CHALLENGE_ORDER if page.opponents[i].unchallenged and i not in self.attempted]
                if not candidates:
                    self.last_message = "已发送挑战尚未同步，不再次消耗次数"
                    return None
                choice = Choice("select", candidates[0])
            self.target = choice.target
            if choice.action == "refresh":
                if f"refresh_{choice.target}" not in controls:
                    return None
                self.phase = "opening_refresh"
            else:
                self.phase = "selecting"
            return self._command(choice.action, self.target, f"处理第 {self.target + 1} 位对手：{choice.action}")
        self.previous = None
        if self.phase in ("opening_refresh", "refreshing"):
            self.last_message = "刷新结果待确认，不执行其他消费或导航"
            return None
        if view.kind == "league":
            if self.formation_stage in ("pending", "opening") and "open_formation" in controls:
                self.formation_stage = "opening"
                return self._command("open_formation", message="进入对战编制")
            if self.formation_stage == "done" and "opponents" in controls:
                self.phase = "reading"
                return self._command("opponents", message="进入对手列表，保留已发送挑战记录")
        if view.kind == "formation":
            if self.formation_stage in ("opening", "dialog") and "auto_form" in controls:
                self.formation_stage = "dialog"
                return self._command("auto_form", message="执行游戏内自动编制")
            if (self.formation_stage == "submitted" or (self.auto_formation and self.formation_stage == "done")) and "confirm_formation" in controls:
                self.formation_stage = "done"
                return self._command("confirm_formation", message="确定对战编制")
        if view.kind == "auto_dialog" and self.formation_stage in ("dialog", "submitted") and "confirm_auto" in controls:
            self.formation_stage = "submitted"
            return self._command("confirm_auto", message="确认自动编制")
        if view.kind == "empty_formation" and self.formation_stage == "done" and not self.empty_sent and "confirm_empty" in controls:
            self.empty_sent = True
            return self._command("confirm_empty", message="确认编制空位提示")
        if view.kind == "home" and "stage" in controls:
            return self._command("stage", message="从已确认主页进入关卡")
        if view.kind == "stage" and "league_entry" in controls:
            return self._command("league_entry", message="从关卡菜单进入大师联盟")
        return None
