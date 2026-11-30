@echo off
rem WORK-557 整队补齐：no_moe x {42,2024} + no_prior x {42,2024}，**顺序**跑，早停口径。
rem stage-1 复用（full 已训：vendor 与 REPO/checkpoints 下都有 stage1_s<seed>.pt），故每档只跑 stage-2。
rem pythonw 无控制台（2026-11-28 教训：python.exe 会被 window-CLOSE 事件打死）。
rem 清理：schtasks /end /tn WORK557_fourw   /   schtasks /delete /tn WORK557_fourw /f
setlocal
cd /d C:\Users\MO_Yongkai\multica_workspaces_cloud\workspace-c8faa36a018a\work-557-a221b7629a32\workdir\quant-lab
set MLFLOW_DISABLE_AGENT_HINT=1
set PYTHONUNBUFFERED=1
set WANDB_MODE=disabled
set LOG=experiments\WORK-557\logs\four_arms_w.log
set PYW=.venv\Scripts\pythonw.exe
echo === four arms start %date% %time% ===>> %LOG%

call :one no_moe 42
call :one no_moe 2024
call :one no_prior 42
call :one no_prior 2024

echo === four arms done %date% %time% ===>> %LOG%
goto :eof

:one
echo --- %1 s%2 gate --->> %LOG%
nvidia-smi --query-gpu=memory.used,utilization.gpu --format=csv,noheader >> %LOG% 2>&1
echo === %1 s%2 START %time% ===>> %LOG%
start /wait "" %PYW% -u scripts\work557_run_arms.py --arm %1 --seed %2 --epochs 50 --exp WORK-557 --workers 2 --threads 8 >> %LOG% 2>&1
echo === %1 s%2 exit %time% ===>> %LOG%
goto :eof
