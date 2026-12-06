# Agy Workspace

Agy Workspace 给 Google Antigravity CLI（`agy`）提供了一个浅色 Linux 桌面窗口。在同一个窗口里，可以切换账号继续当前对话，查看各模型组的剩余额度，也可以单击回复里的链接定位文件或打开网页。

![Agy Workspace 浅色桌面窗口。上方是按模型组显示的额度，下方是终端会话。图中的额度为示例数据。](docs/preview.png)

## 安装

已在 **Fedora 43、GNOME 和 agy 1.5.25** 上验证。先按官方说明安装 Antigravity CLI，确认在 zsh 中运行 `agy --version` 能看到版本号。[Antigravity CLI 安装说明](https://antigravity.google/docs/getting-started/?tab=cli)

在 Fedora 上安装桌面依赖，再运行用户级安装器：

```sh
sudo dnf install git zsh python3-gobject python3-cairo gtk4 libadwaita vte291-gtk4
git clone https://github.com/BNUhex/agy-workspace.git
cd agy-workspace
/usr/bin/python3 install.py
```

从应用菜单打开 **Agy Workspace**，或指定工作目录启动：

```sh
~/.local/bin/agy-ui .
```

安装器会将程序放到 `${XDG_DATA_HOME:-$HOME/.local/share}/agy-workspace`。已有的自定义状态栏会保留。需要替换时运行 `/usr/bin/python3 install.py --replace-statusline`；想沿用自己的 agy 设置，可以用 `--no-statusline` 跳过配置。更新时，在仓库中执行 `git pull --ff-only`，再次运行安装器，然后打开新窗口。

## 在窗口中使用

| 操作 | 使用方式 |
| --- | --- |
| 换账号接着聊 | 点右上角的账号名，选择或添加账号。新账号首次使用需登录。空闲时直接回到原对话和工作目录。仍有任务或未发送的草稿时会先询问，确认交接会结束原会话进程，未发送的文字会丢失。 |
| 查看剩余额度 | 终端上方分别列出各模型组的 5 小时和每周剩余量。原生状态栏提供新读数时立即更新，也可以点 ↻ 主动查询。空闲时每分钟刷新。使用 Gemini API 密钥时，界面会提示该模式不提供订阅额度。 |
| 定位文件或打开网址 | 单击文件链接会在文件管理器中选中该文件，带行列号的引用（如 `src/main.py:42:3`）也会选中对应文件。单击目录会进入该目录，单击网址会打开默认浏览器。相对路径按当前会话的工作目录解析。 |
| 找回历史对话 | 点侧栏的「历史对话」。同一 Linux 用户创建的账号共用本机对话和附件，登录凭据按账号保存。 |

额度来自当前账号的 `agy usage --json` 和 CLI 状态栏。需要在原生终端里临时查看时，也可以输入 `/usage`。[官方额度说明](https://antigravity.google/docs/cli/commands/usage/) · [官方状态栏字段](https://antigravity.google/docs/cli/statusline/)

## 可选的 zsh 集成

想让普通终端也支持账号命令、并在支持的 VTE 终端中启用浅色主题，可以在 `~/.zshrc` 中加入：

```zsh
source "${XDG_DATA_HOME:-$HOME/.local/share}/agy-workspace/agy-light-term.zsh"
```

打开一个新终端后即可使用：

```zsh
agy account list
agy account add 工作
agy account use 工作
agy
```

如果你已经为 `agy` 定义了 shell 函数或别名，可以在自己的函数里调用 `_agy_light_term "$@"` 来使用这些功能。

## 开发与测试

源码位于 `app/`。安装依赖后，在仓库根目录运行离线测试：

```sh
/usr/bin/python3 -m unittest discover -s tests
```

要比较本机的额度面板刷新开销，在图形会话中运行 `/usr/bin/python3 tests/test_quota_performance.py --benchmark`。它使用模拟额度，报告五轮测试的中位耗时和整表重建次数。

本项目是独立的社区前端，使用本机安装的 Google Antigravity CLI。项目源码及原创界面素材采用 [MIT 许可证](LICENSE)。
