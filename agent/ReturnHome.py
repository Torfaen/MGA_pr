from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction


@AgentServer.custom_action("强制返回主页")
class ReturnHome(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        print("[返回主画面] 开始执行返回主画面入口", flush=True)
        try:
            home = context.run_task("返回主画面入口")
            if home is None or not home.status.succeeded:
                print("MGA_TASK_FAILED: [返回主画面] 返回流程失败", flush=True)
                return False
            result = context.run_task("结果检测")
            if result is None or not result.status.succeeded:
                print("MGA_TASK_FAILED: [返回主画面] 主画面结果检测失败", flush=True)
                return False
            print("[返回主画面] 返回及结果检测完成", flush=True)
            return True
        except Exception as exc:
            print(f"MGA_TASK_FAILED: [返回主画面] 执行异常: {exc}", flush=True)
            return False
