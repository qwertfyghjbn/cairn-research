"""2 Worker 接入冒烟：两次独立并发任务、一次双慢任务停止。"""

from smoke_single_worker import main


if __name__ == "__main__":
    raise SystemExit(main(default_workers=2))
