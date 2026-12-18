# 环形导轨实验台 · Rail Studio

面向台达 DVP32ES3 的 Windows 上位机。支持轨迹预览、单段相对运动、现场只读监测、时间戳采样和实验报告。

当前开发基线为 **v1.0**。PLC 通信使用现有程序的 Modbus TCP 接口。

![Rail Studio 离线梯形规划界面，显示运动参数、距离曲线、速度曲线及输入状态](qt_preview.png)

## 快速开始

1. 安装带 Tkinter 的 Windows Python，将 `python` 加入 PATH。v1.0 使用 Python 3.14.7 和 PySide6 6.12.0 验证。
2. 在项目目录运行 `python -m pip install -r requirements-ui.txt` 安装 Qt 界面的依赖。
3. 双击 `导轨实验台.cmd`，默认打开离线梯形规划。也可以运行 `python rail_ui.py`。启动脚本在 PySide6 不可用时打开经典版，经典版可通过 `python console_rail.py` 直接启动。

| 文档 | 内容 |
| --- | --- |
| [v1.0 使用手册](使用手册.md) | 安装、五种模式、现场连接、数据导出、标定和排查 |
| [版本记录](CHANGELOG.md) | v1.0 实现范围、已验证项目和已知限制 |
| [PLC 源工程](鹏城/PLC程序/README.md) | ISPSoft 工程入口、原始配套文件及浏览器可读的程序文本 |
| [触摸屏源工程](鹏城/README.md#触摸屏工程) | EasyBuilder Pro 工程文件、离线查看方式和版本信息 |
| [PLC 接口与联调说明](原程序实验台说明.md) | 寄存器、预检、调试范围和采样细节 |

## 开发与验证

```powershell
python -m unittest -q
```

测试使用模拟设备。当前现场接口默认连接 `192.168.1.5:502`，站号为 `1`。用于其他现场时，应先确认目标 PLC、寄存器语义和停止条件。**实机模式当前的调试速度上限为 50 mm/s，现场停机依赖设备侧保护。**

仓库收录原始 PLC 和触摸屏源工程。实测数据、现场分析和备份由各现场单独保存。仓库中的截图来自上位机的离线规划。
