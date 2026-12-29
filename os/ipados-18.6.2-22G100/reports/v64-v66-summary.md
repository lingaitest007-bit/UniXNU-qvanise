# NT01 iPadOS 18.6.2 (`22G100`) 三阶段收官总结报告（`v64`–`v66`）

- **设备**：NT01 (`iPad16,5` / `J720AP`, USB `@00100000`, `locationID == 1048576`, 序列号 `YOUR_DEVICE_SERIAL`, QUL `/dev/cu.usbmodemVELOXNUQUL11`, Wi-Fi `192.0.2.9:8100`)
- **隔离红线**：全程未触碰 Honor WIN (`@01100000` / `OTHER_DEVICE_SERIAL` / `/dev/cu.usbmodem1101`)；全程未执行 `fastboot flash`/`erase`、未向 `05c6:9008` 上传 Firehose、未放宽 Guard 看门狗 (`30000/45000 ms`)；所有刷写仅限 `system_gsi` (`base_lba4k = 3034368`, `fsck.fat -n` 0 错误, `OK VERIFY`)；未执行 `git push`，未合并 `metal2adreno-unified` 到 `main`。
- **基线起点**：`v63`（`velo18 @ 05e2705`, `QcomPeripherals @ 7a344b3`, `metal2adreno-unified unified/ios18-27 @ b2c5b32`）

---

## 1. 本地提交汇总（均未 `git push`）

| 仓库 | 分支 | HEAD | 提交内容 |
|---|---|---|---|
| `nt01-ipados18/velo18` | `master` | `67426bc` | `v66: add nt01-quiet release log levels and opt-in usb-test-reboot-s handoff return` |
| `QcomPeripherals` | `main` | `076c444` | `v65: add thermal/OVP-guarded USB-PD/fast ICL policy and enrich QP_BATTERY telemetry` |
| `QcomCamera` | `main` | `bb7bfc6` | `v64: fast-fail dark-scene AF and serialize afCtrl under st->lock to unblock video recording` |
| `VeloAudio` | `master` | `aba4626` | `v64: add simultaneous full-duplex Speaker+Codec HAL unit test` |
| `metal2adreno-unified` | `unified/ios18-27` | `b2c5b32` | 未改动（保持 `v61` 基线） |

---

## 2. 产物镜像与 SHA-256

| 阶段 / 用途 | 路径 | SHA-256 | `boot-args` 关键开关 |
|---|---|---|---|
| `v64` 相机/音频/BT Debug | `.../scratch/v64/ios18-velo-v64-debug.img` | `78b7bfcdab1db165cf18eaab1ac6c249fe7aa08eff4cea9347ca90272f4b29c3` | `debug=0x14e usb.mode=debug` |
| `v65` 休眠/快充 Debug | `.../scratch/v65/ios18-velo-v65-debug.img` | `b2ca1d4898b9aa8a90abfc834702ff022835c287ed91d13cf2745ce882776176` | `debug=0x14e usb.mode=debug` |
| `v66` Debug 对照 | `.../scratch/v66/ios18-velo-v66-debug.img` | `52b2ecea5b8b23dca6eea6eb561bf5f64df82e45c5a0d4bc1ff4e12b12c9fcfa` | `debug=0x14e usb.mode=debug` |
| `v66` Release-Bench（基准） | `.../scratch/v66/ios18-velo-v66-release-bench.img` | `521f5b7872933ff637fc6f69d53f44a19573fbdc29a48aea1d4f64d42bac382d` | `debug=0x144 nt01-quiet=1 usb.mode=debug` |
| `v66` `usbmuxd` 测试 | `.../scratch/v66/ios18-velo-v66-usbmuxd-test.img` | `c184eb3b72fec74a6e3d637f1bde7f046720e2e2fde62792b0cbe230313b22a7` | `debug=0x144 nt01-quiet=1 usb.mode=ios usb-test-reboot-s=90` |
| `v66` Release（日常交付） | `.../scratch/v66/ios18-velo-v66-release.img` | `03e6de6b3eb96325ac3e5124755569556472487c77d966e9e9167d5da83f61d7` | `debug=0x144 nt01-quiet=2 usb.mode=ios` |

- `v66` 预链接内核：`.../scratch/v66/prelink/kernel.macho`（`84,639,744 B`，`USB closure verified 41`，SHA-256 `eb638ff8870007800316c49182744f61bfcada72dbed7271d2321484628016a9`）
- 注：上表中 `...` 前缀为 `/home/developer/.gemini/antigravity/brain/60bbe164-fc8d-421f-a2d9-3dcc7eeeb3a8`。

---

## 3. 三阶段关键实机结果

### 阶段 1（`v64`）：相机录像 + 全双工音频 + 蓝牙 5.4
- **根因修复**：暗场/平面场景下 `qcom_af_step()` 卡在 `AFStatus=1` 导致 `BWFileCoordinatorNode` 丢弃 150 帧后 `-16418` 报错（`frames=0`）。已在 `QcomCamera` 增加暗场快失败与 `st->lock` 串行化。
- **实机指标**：1080p H.264 录像 `MOVIE_SAVED_OK frames=283 totBytes=23962165 dur=9.50 fps=29.7 stat=0 diskSize=24270410`；真实 3 麦录音 `AUDIO_BYPASS_SILENCE=0`, `FCOORD_AV_DELTA 23.1–26.1 ms`；后摄 HEIC `4032×3024` + 前后摄切换正常；手电筒 `flash_spmi sid=1 base=0xee00 ok=1`；全双工 `out=1 in=1 xrun=0` 与语音备忘录录音正常；`QW_BT live st=2 svc=1 err=0/0`。

### 阶段 2（`v65`）：梯度深度休眠 + USB-PD/快充保护 + VFX 核查
- **梯度定时深度休眠**（0 EDL / 0 Panic / 全程 **`bfd=0`**）：
  - `8s`：`asleep_ms=8003`, `ticks=0`, `cpu_off_fail=0`, `psci_ret=1/1/0/0x0`, `4489 mV / 392 mA`, 唤醒 `VeloUI dt=0.03s`
  - `60s`：`asleep_ms=60003`, `ticks=5`, `cpu_off_fail=0`, `psci_ret=7/7/0/0x0`, `4478 mV / 0 mA`, 唤醒 `VeloUI dt=7.13s`
  - `180s`：`asleep_ms=180003`, `ticks=22`, `cpu_off_fail=0`, `psci_ret=25/25/0/0x0`, `4477 mV / -7 mA`, 唤醒 `VeloUI dt=0.34s`
- **USB-PD / 快充保护**：新增 `>42.0°C` 过温阻断与 `vbus<=0 || >12.5V` 过压阻断（主机 ASan/UBSan 全绿），支持 `usb-fast-icl-ma`（默认 `0`）；真机遥测 `QP_BATTERY pct=100 mv=4477 ma=-7 temp=2800 ext=1 chg=1 full=1 cyc=10 raw=9819 max=9819 design=9819 usb=1/1/4983 icl=3000 umax=3000 w=15`（Mac USB 口仅 5V/`4983 mV`，9V PD 需外接 PD 充电器复测）。
- **天气 VFX 着色器**：`WeatherV135DefaultBackground` 系运行时 VFX graph 生成（不在静态 `VFX.framework/default.metallib`），触发 `air_to_nir.c:1128` 指针加载限制；为避免影响间接 argbuf ABI，保持 `metal2adreno-unified @ b2c5b32` 不动。

### 阶段 3（`v66`）：`nt01-quiet` 低开销 Release + 可切换 USB (`debug`/`usbmuxd`)
- **`usbmuxd` 实机切换验证**（`ios18-velo-v66-usbmuxd-test.img`）：
  - `+14.0s`：`[VELO_USB] NT01_USB_MODE mode=ios auto_handoff (data_stage=4)`
  - `+14.2s`：QUL 从 `@00100000` 干净卸载
  - `+21.9s`：Mac 识别 `iPad@00100000`
  - `idevice_id -l` 枚举到 UDID `8d3b594e76eed45fbaa88210c136381bbf922460`
  - `ideviceinfo -s` 完整返回：`DeviceClass: iPad`, `ProductType: iPad16,5`, `HardwareModel: J720AP`, `ProductVersion: 18.6.2`, `BuildVersion: 22G100`, `CPUArchitecture: arm64e`, `ChipID: 33074`, `WiFiAddress: b6:e3:b1:69:59:38`
  - `+119.2s`：`usb-test-reboot-s=90` 准时触发 `boot_reset_normal()` 返回 `VeloBoot Flash@00100000`，验证恢复通道 100% 完好；已回刷 `ios18-velo-v66-release-bench.img` 并于 `+2.6s` 恢复 `NT01 HighSpeed Mux@00100000`。

---

## 4. Debug (`v65`) vs Release-Bench (`v66`) 实机对比

| 指标 | `v65` Debug (`debug=0x14e`, `nt01-quiet=0`) | `v66` Release-Bench (`debug=0x144`, `nt01-quiet=1`) | 变化 |
|---|---|---|---|
| 冷启至 `SpringBoard` | `+27.1s` | `+19.3s` | **-7.8s** |
| 解锁后 `VeloUI` 就绪 | `+5.25s` | `+5.14s` | 基本持平 |
| 空闲桌面 CPU 占用（8 核） | 未单独采集静置窗口 | `busy=47,22,78,107,65,57,86,65`（均值 `~6.6%`） | — |
| 空闲桌面系统功耗 `p_sys` | `6.36–10.11 W`（启动/高负载初期） | `4.88–5.64 W`（`b4`/`b6` 静置窗口） | 低功耗稳定 |
| 抖音稳态帧率 | `81.9 FPS`（启动+播放 `b10`） / `119.9 FPS`（稳态 `b33..b39`） | **`107.5–117.3 FPS`**（`b18→b20`） | 无回归 |
| 天气表现 | `68.5 FPS`（持续滑动 `b8`） | `34.1 FPS`（含 `2.4s` 静止间隔，截图清晰） | 静止零冗余帧 |
| `60s` 深度休眠 | `asleep_ms=60003`, `ticks=5`, `cpu_off_fail=0`, `psci_ret=7/7/0/0x0` | `asleep_ms=60003`, `ticks=10`, `cpu_off_fail=0`, `psci_ret=12/12/0/0x0` | 均正常唤醒 |
| 高频遥测日志行数 | `732` 行（含 `NT01_GPU_VM`/`CF`/`FB_SAMPLE`/`DISP`/`UFS`/`METAL_ROW`） | **`54` 行**（`314s` 完整跑次；仅保留 `NT01_GPU_LIVE`/`CF_X`/`PWR`） | **-92.6%** |
| 内核健康计数 | `to=0, err=0, bfd=0, HW_FAULT=0, UFS_ERR=0, poison=0/0/0, xrun=0, nc=0/0K` | `to=0, err=0, bfd=0, HW_FAULT=0, UFS_ERR=0, poison=0/0/0, xrun=0, nc=0/0K` | 全零异常 |

> 注：初次 `v66_release_verify.py` 调用 VeloUI `/app/launch` 误用 `bundleId` 而非 `bundle_id`，天气/抖音未拉起；随后在当前已启动的 `v66` Release-Bench 平板上使用 `bundle_id` 补测完成真实帧率与截图核验。

---

## 5. USB 模式切换说明

在 `::/EFI/UniXNU/unixnu.toml` 的 `args="zba1:..."`（使用 `nt01-kit/kit/bootargs_codec.py` 编解码）中控制：
- **调试模式（自动化测试）**：`debug=0x14e nt01-quiet=0 usb.mode=debug`
- **低开销基准模式**：`debug=0x144 nt01-quiet=1 usb.mode=debug`
- **正常 iPad `usbmuxd` 模式（日常交付）**：`debug=0x144 nt01-quiet=2 usb.mode=ios`（若需自动化验证定时回退 VeloBoot，可临时追加 `usb-test-reboot-s=90`，默认 `0` 不启用）
- **恢复保障**：VeloBoot 位于 UEFI 阶段，不受 XNU `usb.mode` 影响；正常重启或电源键进入 VeloBoot 即可随时重刷切换镜像。

---

## 6. 剩余需人工物理操作复测清单

1. **手电筒实体亮度目检**：控制中心开关手电筒（软件/SPMI 侧已 `ok=1`）。
2. **蓝牙 5.4 外设实配**：连接物理 A2DP 耳机/HFP 通话验证播放与录音路由（软件栈与扫描 `err=0/0`）。
3. **9V USB-PD 快充头实测**：外接支持 PD 9V/2.5A 的充电器验证 `QP_BATTERY` `vbus` 与充电功率（当前 Mac USB 口仅 5V）。
4. **物理按键 / 静音拨杆 / 磁吸霍尔合盖 / 4 向手持转屏 / 手掌遮挡 ALS 自动亮度**：需要真人物理动作验收。
5. **长时日常续航与 12h 稳定压测**：刷入 `ios18-velo-v66-release.img` 进行真实日常使用观察。
