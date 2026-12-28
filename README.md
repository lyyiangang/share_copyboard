# Ubuntu ↔ iOS 共享剪贴板

同一局域网内互传文字和图片。Ubuntu 端是一个常驻服务，iOS 端用「快捷指令」或 Safari 网页，不用装 App。

## 使用

- 安装或更新：`./install.sh`（在 Ubuntu 桌面机上运行，不需要 sudo，登录后自动启动）
- 显示手机地址和二维码：`./share_clipboard.py url`
- iOS 快捷指令的设置步骤：手机打开网页，展开页面底部的「设置快捷指令」

| 方向 | 操作 |
|---|---|
| Ubuntu → iPhone | Ubuntu 上照常复制，手机运行「从 Ubuntu 取」，然后粘贴 |
| iPhone → Ubuntu | 手机上照常拷贝，运行「发到 Ubuntu」，Ubuntu 上直接粘贴 |

## 限制

- iOS 不允许后台读写剪贴板，所以手机端每次都要触发一下（轻点背面、主屏幕图标或 Siri）。
- 只支持文字和图片，图片格式为 JPEG / PNG 等，不支持 HEIC。遇到 HEIC 时，在快捷指令里先加一步「转换图像」为 JPEG。
- 富文本只保留纯文字；Ubuntu 上复制文件时，得到的是文件路径。
- 传输是未加密的 HTTP，靠地址里的密钥鉴权，只应在可信的局域网里使用。拿到该地址的人可以读写你的剪贴板。

## 维护

- 配置：`~/.config/share-clipboard/config.json`（端口和密钥）。删掉它再运行 `./install.sh` 会更换密钥，手机端要更新地址。
- 日志：`journalctl --user -u share-clipboard`
- 卸载：`systemctl --user disable --now share-clipboard`
- Ubuntu 的 IP 变了手机就连不上：在路由器里给它绑定固定 IP，或把地址里的 IP 换成 `主机名.local`。
- 测试：见 `test_share_clipboard.py` 开头的说明。
