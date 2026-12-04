# 变更记录

## v1.0.26-op15-rc.1 (2026-12-04)

- **预发布，真机未验证**；仅供具备备份和救援手段的测试设备使用，延续现有 auto 自动加载策略，不替换稳定版。
- 同步 userns 归属判断的无锁修复，避免权限检查路径进入可睡眠的 mutex（上游 `c138acd`）。
- 配对 Type_info 初始化、失败回滚及卸载清理；IPC sysctl 按对象分配者选择构建或运行内核布局，并补齐权限回调的反向偏移（上游 `7af2f61`、`dfae067`）。
- 换源脚本支持 Debian deb822、源查看和经挂载身份核验的运行中 img 容器；保留第三方源和用户配置，备份及写入原子发布，失败返回非零。
- 保留本地 DDL kprobe、WebUI 和启动策略；不引入 pid_max 常驻监控、userns_adopt 或新版 hook 框架。
- 六个模块用 WSL 中的 clang-r536225 / android16-6.12 DDK 重新编译；43 项宿主检查（含 33 个可执行断言）、65 项脚本测试和 shell 语法检查通过，Android 运行时兼容性仍待真机验收。

## v1.0.25-op15 (2026-12-04)

- WebUI 重做：构成主义版式，配色按 ANSI Z535.1 / ISO 3864 / ISO 7010 警示色与 MD3 表面角色取值；深色 / 浅色两版，默认跟随系统，可手动切换并记住。
- 每行可单独加载 / 卸载；「全部卸载」需二次确认；操作期间按钮禁用。
- 进度条与状态方块：绿 = 已加载，红 = 本次操作失败；加载选择框改为黄底黑框黑勾。
- 去掉 5 秒轮询，改为操作后刷新 / 回到前台刷新 / 手动刷新；日志回显实际执行的命令。
- 6 个 `.ko` 与 v1.0.24-op15 一致，未重编内核。

## v1.0.24-op15 (2026-10-31)

- 只保留 **auto** 一个包（safe / lite 删除），文件名简化为 `phDroid-OP15-v1.0.24.zip`。
- WebUI 精简为**只保留模块加载菜单**：6 个模块复选框、加载选中、全部卸载、状态点、输出日志；删除容器管理、主题、诊断、网络优化、userns 等页面。
- 加载按依赖顺序逐个 `insmod`（已加载跳过），卸载按倒序 `rmmod`。
- 其余不变：ddl kprobe 守卫、pid_max 两段 clamp、KMI 校验、bootloop 守卫。

## v1.0.21-op15 (2026-10-29)

- **vendor ddl 守卫**：改为 kprobe 挂在 `update_ddl_hit_history` 入口，`p->pid >= PID_MAX_DEFAULT` 的调用直接返回，不再执行函数体。
  依据官方源码 `sa_ddl.c`：`ddl_sdata[PID_MAX_DEFAULT]` 是静态数组，`ddl_sdata[p->pid]` 无上界检查；旧版“替换指针”的方案在该内核上根本不生效。
- 参数语义：`ddl=1`（默认）挂守卫；`ddl=0` 完全不动 vendor 代码。
- 加载器显式传 `ddl=1`。
- 版本号统一升到 `v1.0.21-op15`（versionCode 10022），三个变体同时重打包。

## v1.0.20-op15

- 首次产出 6 个模块：`droid_lkm` / `vendor` / `misc` / `pids` / `macvlan` / `ip6table_nat`，基于 pmb110 基座 + DDK `android16-6.12`（KMI gen 6，clang-r536225）。
- 机型限制删除，只保留 KMI 校验（`*-android16-6-*`）。
- 修复 WebUI 把模块目录写死成 `/data/adb/modules/Droidspaces` 导致的“缺少 post-fs-data.sh”。
- 增加 `META-INF` 安装器、`customize.sh`、`load.sh`、`tools/confirm.sh` / `preflight.sh` / `postcheck.sh` / `crashlog.sh`。
- 三个变体：`auto`（无 no_boot，开机加载）、`safe`（带 no_boot）、`lite`（只加载 droid_lkm + vendor）。