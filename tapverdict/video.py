"""Видео эпизода (agent.py --video): adb screenrecord отрезками, файлы - runs/<время>/video/<эпизод>_<n>.mp4.

screenrecord пишет не дольше 180 с, поэтому отрезки идут подряд; между ними - пропуск около секунды.
Сбой записи прогон не прерывает: файла просто не будет. В видео, как и в снимках, бывают личные данные.
"""
import subprocess
import threading
from pathlib import Path

SEGMENT = 180
REMOTE = "/sdcard/tapverdict_{}_{}.mp4"


def files(out, ep_id):
    """Пути видео эпизода относительно каталога прогона."""
    return sorted(f"video/{p.name}" for p in (Path(out) / "video").glob(f"{ep_id}_[0-9]*.mp4"))


class Recorder:
    def __init__(self, sh, session, out, ep_id):
        """sh(args, timeout) -> (rc, вывод); session - путь к session.sh (даёт $ADB и ANDROID_SERIAL)."""
        self.sh, self.session, self.out, self.ep = sh, str(session), Path(out) / "video", ep_id
        self.stop_event, self.count = threading.Event(), 0
        self.thread = threading.Thread(target=self._record, daemon=True)

    def _adb(self, command, timeout=60):
        return self.sh([self.session, "run", "sh", "-c", f'"$ADB" {command}'], timeout)

    def _record(self):
        while not self.stop_event.is_set():
            remote = REMOTE.format(self.ep, self.count)
            self.count += 1
            rc, text = self._adb(f"shell screenrecord --bit-rate 2000000 --time-limit {SEGMENT} {remote}", SEGMENT + 30)
            if rc not in (0, 130) and not self.stop_event.is_set():
                print(f"ВНИМАНИЕ: видео {self.ep}: rc={rc} {text[-200:]}")
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop_event.set()
        while self.thread.is_alive():  # отрезок мог стартовать уже после сигнала - сигнал повторяется
            self._adb("shell pkill -2 -f tapverdict_", 30)
            self.thread.join(1)
        self.out.mkdir(exist_ok=True)
        for n in range(self.count):
            remote = REMOTE.format(self.ep, n)
            self._adb(f"pull {remote} '{self.out / f'{self.ep}_{n}.mp4'}'")
            self._adb(f"shell rm -f {remote}")
        return False
