# AnhuToolbox

AnhuToolbox 是一款运行于 Windows 的桌面通信调试与数据处理工具集，面向设备联调、接口调试和日常开发辅助。

## 项目简介

AnhuToolbox 将串口、TCP 服务端、TCP 客户端、MQTT、WebSocket 和 HTTP 集成在同一个工作台中，并通过“项目”统一管理工作环境。

每个项目拥有独立的通信参数、编辑内容和最后使用模式。切换到不同项目时，程序会恢复该项目自己的串口、TCP、MQTT、WebSocket 和 HTTP 配置，适用于同时维护多套设备或多套接口环境的场景。

## 主要功能

- **通信调试**：支持串口、TCP 服务端、TCP 客户端、MQTT、WebSocket 和 HTTP。
- **MQTT 本地服务端**：可选安装内置 Mosquitto，在本机或局域网启动 MQTT Broker，并支持匿名或账号密码连接。
- **项目管理**：不同项目之间的六种通信模式和编辑内容相互独立。
- **数据处理**：提供进制与编码转换、校验计算、JSON 格式化、正则测试、文本对比和列表处理等工具。
- **开发辅助**：包含时间戳转换、批量二维码、金额转换、网络检测等常用功能。
- **抓包分析**：内置 TShark 抓包引擎，可查看、过滤并保存 pcapng 数据包。
- **内置桌宠**：可在“设置”或系统托盘中启用透明桌面宠物，并按需安装内置的“种菜小游戏”。
- **AI 聊天**：内置“安小护”通用 AI 助手，复用桌宠的 OpenAI 兼容配置，支持多套模型配置自由切换、项目会话、模型与推理强度、K token 上下文窗口、可预览和定位的图片/PDF/Office/文本/文件夹附件、流式回复、多步骤自动工具循环、长对话状态摘要，以及可执行受限工作区文件与 PowerShell 命令、截图、上传、下载和定位文件的权限控制代理。
- **工具扩展**：支持集成常用第三方工具和本地自定义工具。
- **自动更新**：优先从自建服务器检查、下载新版本，GitHub Release 作为备用下载源。

## 运行平台

Windows 桌面环境，基于 Python 与 PySide6 构建。

## 适用场景

- 串口设备和网络设备调试
- MQTT、WebSocket、HTTP 接口联调
- 多设备、多环境配置管理
- 日常数据转换与开发辅助处理

## 从源码运行

在项目根目录创建虚拟环境并安装依赖：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

启动程序：

```powershell
.\.venv\Scripts\python.exe main.py
```

## 构建 Windows 程序

项目使用源码仓库中的 `AnhuToolbox.spec` 作为唯一打包配置。该文件随源码提交，
包含图标、界面资源、Qt 中文翻译、WebEngine 与 OCR 等运行时依赖；不要删除或将
它加入 `.gitignore`。

完成依赖安装后，可以直接运行快速构建脚本：

```powershell
.\build.ps1
```

也可以直接执行同一份 PyInstaller 配置：

```powershell
.\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean AnhuToolbox.spec
```

两种方式都会生成目录版程序：

```text
dist\Anhu百宝箱\Anhu百宝箱.exe
```

构建前，`AnhuToolbox.spec` 会校验 `tools`、`capture` 和 `mqtt` 第三方运行时资源。
如果从裁剪过的源码包构建，需要先补齐仓库中的这些资源目录。

需要同时生成更新器、Inno Setup 安装包和 `latest.json` 时，使用完整发布脚本：

```powershell
.\build_release.ps1 -NotesFile ".\release_notes.txt"
```

完整发布还需要安装 Inno Setup 6。安装包输出到
`installer\AnhuToolbox_Setup_<版本号>.exe`。
