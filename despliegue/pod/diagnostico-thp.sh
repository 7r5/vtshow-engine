#!/bin/sh
# Solo lectura: no cambia nada del pod ni de la máquina. Se corre DENTRO del contenedor del pod:
#   docker compose -f despliegue/pod/compose.yaml [-f despliegue/pod/compose.escenas.yaml] exec -T pod sh -s < diagnostico-thp.sh
# Dice si la memoria de FFmpeg está en páginas enormes del kernel (THP). Hipótesis del issue 15 de vtshow-engine.
T=/sys/kernel/mm/transparent_hugepage
echo "== configuración de THP =="
for f in enabled defrag khugepaged/scan_sleep_millisecs khugepaged/pages_to_scan khugepaged/max_ptes_none; do
  echo "$f: $(cat $T/$f 2>/dev/null || echo '(no se puede leer)')"
done
echo "== contadores del kernel (de toda la máquina virtual) =="
grep -E '^(thp_fault_alloc|thp_collapse_alloc|thp_collapse_alloc_failed|nr_anon_transparent_hugepages) ' /proc/vmstat
echo "== procesos (kB) =="
for p in /proc/[0-9]*; do
  c=$(cat "$p/comm" 2>/dev/null) || continue
  case "$c" in
    ffmpeg|chromium|chrome|Xvfb|pulseaudio|mediamtx)
      printf '%s pid %s: ' "$c" "${p#/proc/}"
      grep -E '^(Rss|Anonymous|AnonHugePages):' "$p/smaps_rollup" 2>/dev/null | tr -s ' ' | tr '\n' ' '
      grep -E '^THP_enabled:' "$p/status" 2>/dev/null | tr -s ' \t' ' ' | tr '\n' ' '
      echo "| edad: $(ps -o etime= -p "${p#/proc/}" 2>/dev/null | tr -d ' ')"
      ;;
  esac
done
echo "== cgroup =="
for f in /sys/fs/cgroup/memory.stat /sys/fs/cgroup/memory/memory.stat; do
  if [ -r "$f" ]; then
    grep -E '^(anon|anon_thp|file|total_rss|total_rss_huge) ' "$f"
  fi
done
exit 0
