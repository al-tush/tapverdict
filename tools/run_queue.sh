#!/bin/bash
# Очередь прогонов оценки VLM: модели по одной (параллельные делят GPU и искажают время).
# Для каждой: ждёт, пока модель появится в `ollama list`, затем
#   1) vlm --no-text на всём эталоне -> results/r_vlm_<tag>_notext.jsonl
#   2) vlm с текстом на --limit 10       -> results/r_vlm_<tag>_text10.jsonl
# и пишет память модели из `ollama ps`. Сводка - results/queue.log (строки SUMMARY/MEM).
# Запуск вне песочницы: nohup ./run_queue.sh qwen3-vl:8b gemma3:4b ... > /dev/null 2>&1 &
TOOLS="$(cd "$(dirname "$0")" && pwd)"
cfg_sh=$(python3 "$TOOLS/../tapverdict/config.py" --sh) || exit 2
eval "$cfg_sh"
cd "$CFG_VLM_DIR"   # results/ - у адаптера
PY=~/.venvs/archive-semantic-arm64/bin/python
LOG=results/queue.log
for m in "$@"; do
  tag=$(echo "$m" | tr ':.' '__')
  until ollama list | awk '{print $1}' | grep -qx "$m"; do
    grep -q DONE results/pulls.log 2>/dev/null && ! pgrep -f "ollama pull" >/dev/null && { echo "$(date +%T) $m SKIP: не скачана" >> $LOG; continue 2; }
    sleep 30
  done
  echo "$(date +%T) $m start" >> $LOG
  $PY "$TOOLS/vlm_eval.py" --method "vlm:$m" --no-text --out "results/r_vlm_${tag}_notext.jsonl" > "results/r_vlm_${tag}_notext.log" 2>&1
  echo "$(date +%T) $m notext $(grep SUMMARY results/r_vlm_${tag}_notext.log)" >> $LOG
  echo "$(date +%T) $m MEM $(ollama ps | awk -v m="$m" '$1==m{print $3,$4,$5,$6}')" >> $LOG
  $PY "$TOOLS/vlm_eval.py" --method "vlm:$m" --limit 10 --out "results/r_vlm_${tag}_text10.jsonl" > "results/r_vlm_${tag}_text10.log" 2>&1
  echo "$(date +%T) $m text10 $(grep SUMMARY results/r_vlm_${tag}_text10.log)" >> $LOG
  ollama stop "$m" 2>/dev/null
done
echo "$(date +%T) QUEUE DONE" >> $LOG
