# 环形导轨实验台 · Rail Studio

面向台达 DVP32ES3 的 Windows 上位机。支持轨迹预览、单段相对运动、现场只读监测、时间戳采样和实验报告。

当前主分支包含 **v1.1.0-beta.1** 的脉冲系数校准向导。PLC 通信使用现有程序的 Modbus TCP 接口。

![Rail Studio 离线梯形规划界面，显示运动参数、距离曲线、速度曲线及输入状态](docs/images/qt_preview.png)

## 目录与版本

| 目录 | 内容 |
| --- | --- |
| [rail_studio](rail_studio/) | Python 上位机、模拟器和报告模板 |
| [vendor](vendor/) | 原厂 PLC 和触摸屏工程 |
| [tests](tests/) | 离线测试 |
| [docs](docs/) | 使用手册、接口说明、标定模板与截图 |
| `runs/` | 运行后生成的本地记录，Git 忽略 |

`v1.0.0` 保存原始压缩包内的文件，`v1.1.0-beta.1` 保存目录整理前的校准版本。两个标签使用原目录结构。下列命令均在主分支仓库根目录运行。

## 快速开始

已有 `rail` 环境可跳过创建步骤。

```powershell
conda env create -f environment.yml
conda activate rail
python -m rail_studio.rail_ui
```

也可直接使用系统 Python。

1. 安装带 Tkinter 的 Windows Python，将 `python` 加入 PATH。v1.0 使用 Python 3.14.7 和 PySide6 6.12.0 验证。
2. 在项目目录运行 `python -m pip install -r requirements.txt` 安装 Qt 界面的依赖。
3. 双击 `导轨实验台.cmd`，默认打开离线梯形规划。启动脚本优先使用当前 Python，缺少 Qt 或 Tk 时尝试用户 Anaconda 目录下的 `rail` 环境，两者均不可用时回到经典版。也可以在已激活的环境中运行 `python -m rail_studio.rail_ui`。

**离线体验校准**　在 Qt 主界面左侧「脉冲系数」下点「校准」，保留「离线演练」。点「模拟并添加」，再点「进入独立验证」，更换目标距离后再次点「模拟并添加」，最后点「复核结果」。演练无需网线，不写入正式配置。测量步骤和恢复方法见[使用手册](docs/使用手册.md)第 7 节。

| 文档 | 内容 |
| --- | --- |
| [使用手册](docs/使用手册.md) | 安装、五种模式、现场连接、数据导出、标定和排查 |
| [版本记录](CHANGELOG.md) | v1.0 实现范围、已验证项目和已知限制 |
| [PLC 源工程](vendor/PLC/README.md) | ISPSoft 工程入口、原始配套文件及浏览器可读的程序文本 |
| [触摸屏源工程](vendor/README.md#触摸屏工程) | EasyBuilder Pro 工程文件、离线查看方式和版本信息 |
| [PLC 接口与联调说明](docs/原程序实验台说明.md) | 寄存器、预检、调试范围和采样细节 |

## 开发与验证

```powershell
python -m unittest -q
```

测试使用模拟设备。当前现场接口默认连接 `192.168.1.5:502`，站号为 `1`。用于其他现场时，应先确认目标 PLC、寄存器语义和停止条件。**实机模式当前的调试速度上限为 50 mm/s，现场停机依赖设备侧保护。**

仓库收录原始 PLC 和触摸屏源工程。实测数据、现场分析和备份由各现场单独保存。仓库中的截图来自上位机的离线规划。
