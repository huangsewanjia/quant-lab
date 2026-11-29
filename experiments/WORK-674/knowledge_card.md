# WORK-674｜K 线图 CNN「指标增量」复现：无 GPU 下的协议可行性、seed 主导与三处实现陷阱

指标组是否真有增量：原文（arXiv:2611.30584v1）判「无」；本单在公开 A 股日频数据上**未复现**——
不是"有增量"，而是 Δ 的符号由随机初始化主导，两个 seed 给出相反结论。

## 事实（数据快照 sha256 00df69a9fced9326cb397dd0037fb5fe6e3afa599fdb2e3c9a2645616c77810b；2021-2025，10bps，5 日不重叠，243 期）

- OHLC-only / seed 42: CAGR -4.65%, SR -0.34, NW(1) t -0.76, IC +0.0102
- OHLC-only / seed 20261126: CAGR +0.04%, SR +0.06, NW(1) t +0.13, IC +0.0135
- OHLC+Volume / seed 42: CAGR +3.82%, SR +0.41, NW(1) t +0.95, IC +0.0243
- OHLC+Volume / seed 20261126: CAGR -1.89%, SR -0.13, NW(1) t -0.30, IC +0.0092
- OHLC+Trend / seed 42: CAGR +15.37%, SR +1.12, NW(1) t +2.41, IC +0.0330
- OHLC+Trend / seed 20261126: CAGR -3.88%, SR -0.31, NW(1) t -0.70, IC +0.0107
- OHLC+Momentum / seed 42: CAGR +8.48%, SR +0.66, NW(1) t +1.38, IC +0.0299
- OHLC+Momentum / seed 20261126: CAGR -5.85%, SR -0.49, NW(1) t -1.08, IC +0.0046
- OHLC+Volatility / seed 42: CAGR +14.55%, SR +1.13, NW(1) t +2.48, IC +0.0297
- OHLC+Volatility / seed 20261126: CAGR -1.68%, SR -0.13, NW(1) t -0.28, IC +0.0132

## Δ（相对 OHLC-only，配对差序列，10bps）

- OHLC+Volume / seed 42: Δ +8.46pp, t1 +1.32
- OHLC+Trend / seed 42: Δ +20.02pp, t1 +2.47
- OHLC+Momentum / seed 42: Δ +13.12pp, t1 +1.73
- OHLC+Volatility / seed 42: Δ +19.19pp, t1 +2.59
- OHLC+Volume / seed 20261126: Δ -1.93pp, t1 -0.31
- OHLC+Trend / seed 20261126: Δ -3.92pp, t1 -0.65
- OHLC+Momentum / seed 20261126: Δ -5.89pp, t1 -1.35
- OHLC+Volatility / seed 20261126: Δ -1.72pp, t1 -0.69

## 可复用的四条经验

1. **CPU-only 时别照抄样本量**。61k 样本 × 3 epoch（约 26 万次访问）得不到原文 2.22M 样本的能力；
   OHLC-only 样本外 AUC 0.50–0.53、IC 0.005–0.033，扣 10bps 后净年化为负。判词只能落在"这套受限条件下没检出"。
2. **验证集基率会毁掉"准确率闸门"**。本单验证段（2019–2020）正样本率 58.75%，恒预测"涨"即得 58.75%
   准确率；用准确率选 epoch 与设闸门都会失真，必须同时看 AUC。
3. **十分位规则必须一处定义、两处逐字实现**。建模侧 `min((rank*10)//n, 9)` 与复算侧切片在 n 非 10 的倍数时
   差一个边界股；实测能让复算"发现"约 2pp/年的假偏差。NW 的 γ_k 也一样：统一 1/T，别一处 1/(T−k)。
4. **小样本 era 的动量会反转**。2013–2018 的 20 日动量与未来 5 日收益相关 +0.106，2019 后为负；
   只用 37 个训练日期（v1.0）会让模型学到会反转的特征，样本外反向预测（验证 AUC 0.46）。

## 环境事实

- 运行时无 GPU：i3-12100F（4 核 8 线程），`nvidia-smi` 不存在、`/dev/nvidia*` 缺失。
  向量化渲染 1685 图/s（9 通道）；(16,32,64,64) CNN 训练 678/s、推理 2315/s（channels_last）。
- `np.random.RandomState(seed*100003+ep)` 在 seed=20261126 时溢出 2^32−1 直接抛错，须取模。
- `suspend_d` 实际列为 `ts_code/trade_date/suspend_timing/suspend_type`；涨跌停比较必须用未复权收盘价。
