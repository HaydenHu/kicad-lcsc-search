# KiCad 11 立创 / 立创EDA 元件搜索插件

在 KiCad 11 内直接搜索立创商城（LCSC）与立创EDA器件库的元件，可预览、放置到原理图/PCB，或保存为 KiCad 本地符号库、封装库和 3D 模型。

基于 **KiCad 11 IPC API**（`kipy`），不依赖 KiCad 11 起已停用的旧 `pcbnew` SWIG API。搜索无需登录或 API Key。

![插件界面](https://raw.githubusercontent.com/HaydenHu/kicad-lcsc-search/main/resources/icon.png)

---

## 功能

- **双搜索源**：立创商城与立创EDA器件库，顶部下拉切换
- **多语言与区域自动切换**：界面支持简体中文 / English，默认跟随系统语言（也可在「库设置」中手动切换）。中文界面使用立创商城中国站与人民币（¥）价格；非中文界面自动使用英文站（LCSC / JLCPCB 海外接口）与美元（$）价格
- **四类预览**：实物照片、3D 模型、符号、封装同屏显示（田字布局，双击实物/3D 可放大占满预览区）
- **IPC 交互放置**：选中元件点「放置到原理图 / PCB」，元件吸附到鼠标指针，在编辑器中单击放下（`R` 旋转，`Esc` 取消）
- **保存本地库**：符号库 `.kicad_sym`、封装库 `.pretty/`、3D 模型 `.3dshapes/`，自动加入 KiCad 全局库表
- **排序与多选**：点击「库存」「价格」列标题切换升/降序；列表支持多选，可批量放置、保存、打开页面和数据手册
- **可调布局**：拖拽搜索结果栏右侧/下侧分隔条可自由扩大或缩小结果列表与预览区，拖拽窗口边缘时表格行高/列宽同步按比例伸缩，比例自动记住，双击分隔条恢复默认
- **数据手册**：点「数据手册」在浏览器打开所选元件的 PDF；搜索结果无直链时自动从商品页提取，仍无则打开商品页供手动查找
- **3D 模型**：按封装焊盘与 3D 模型真实坐标对齐（含 EasyEDA 模型旋转与 Y 轴方向修正，Type-C 等元件不再错位），顶层/底层铜箔焊盘分上下两层显示；通孔焊盘显示连接顶层与底层焊盘的镀铜孔壁圆柱（金属化孔），软件光栅化渲染无需外部 3D 引擎；保存本地库时使用立创 STEP 模型
- **版本显示**：主窗口标题、设置对话框与所有提示/错误弹窗标题均显示插件版本号（当前 `v1.2.0`）

---

## 安装

### 方式一：插件管理器（推荐）

1. 从 [Releases](https://github.com/HaydenHu/kicad-lcsc-search/releases/latest) 下载最新版 `kicad-lcsc-search-1.2.0-pcm.zip`
2. KiCad → 工具 → 插件和内容管理器 → 从文件安装 → 选择该 zip
3. **完全退出并重启 KiCad**（重要：首次安装或升级后，KiCad 需要重启才会加载插件写入的全局库表，否则放置时可能报 `symbol 'LCSC_KICAD:xxx' not found`）

### 方式二：手动安装

把 `com_lcsc_kicad_search` 文件夹放到 KiCad 插件目录：

| 系统 | 路径 |
|---|---|
| Windows | `%APPDATA%\kicad\11.0\3rdparty\plugins\` |
| macOS | `~/Library/Application Support/kicad/11.0/3rdparty/plugins/` |
| Linux | `~/.config/kicad/11.0/3rdparty/plugins/` |

**注意**：`kipy` 优先使用 KiCad 11 自带的版本；若 KiCad 安装缺少 kipy 组件，插件会自动回退到随包附带的 `kipy_bundled/kipy`（同样无需安装）。其余依赖（wxPython、easyeda2kicad、protobuf、pynng、zstandard）由 KiCad 在首次运行时自动安装到插件独立 venv。`requirements.txt` 默认配置了清华 + 阿里镜像，国内网络可直接安装。

首次安装后按钮可能延迟几秒才响应，这是后台正在装依赖。若依赖安装失败，打开插件时会弹出窗口，直接给出手动安装命令。

---

## 使用

1. 在原理图或 PCB 编辑器中，点击工具栏的插件图标打开窗口
2. 顶部选择搜索源，输入关键字（C 编号、型号或关键词，如 `C25804`、`STM32F103C8T6`、`10k 0603`），回车或点「搜索」
3. 单击结果行查看四类预览；双击实物或 3D 预览可放大，再双击还原
4. 根据需要进行操作：
   - **放置**：点「放置到原理图」或「放置到 PCB」，切回 KiCad 编辑器，移动鼠标到目标位置后单击放下
   - **保存库**：点「保存符号库」「保存封装库」或「保存符号+封装+3D」
   - **打开页面**：点「打开立创页面」在浏览器查看该元件详情
   - **数据手册**：点「数据手册」打开 PDF 数据手册；支持多选，会自动去重后逐个打开

### 库设置

点「库设置」可配置：

- **语言**：跟随系统（自动）/ 简体中文 / English。中文界面搜索立创商城中国站并显示人民币（¥）；非中文界面搜索英文站并显示美元（$）。切换后插件窗口会自动重新打开
- **KiCad 库根目录**：保存库文件的路径
- **库昵称**：生成库的前缀（LIB_ID 前缀）
- **原理图初始位置**：放置符号的起始坐标（mm）

---

## 常见问题

**Q: 打开插件没反应 / 提示缺依赖？**
A: 依赖安装是后台进行的，首次使用请等待十几秒。若弹出依赖缺失窗口，可直接点「是」自动安装；也可以双击插件目录下的 `install_dependencies.bat`（Windows 一键安装/修复依赖，自动创建插件 venv、清理中断安装的残留、使用清华+阿里镜像安装并校验），完成后重启 KiCad。窗口里也给出了手动 pip 命令作为兜底。

**Q: 报错「找不到 KiCad 自带的 kipy 模块」或「已找到 kipy 但导入失败」？**
A: 多数是插件 venv 缺少 `protobuf` / `pynng` / `zstandard`（`import kipy` 依赖它们）。运行 `install_dependencies.bat` 即可修复；也可在插件目录执行 `"<插件 venv>\Scripts\python.exe" lcsc_action.py --diagnose` 查看具体缺失项。诊断输出中的 `kipy source` 会显示 `kicad`（使用 KiCad 自带）或 `bundled`（使用插件内置兜底副本）；若两者都不可用，说明安装包缺少 `kipy_bundled` 目录，或 KiCad 安装需要修复。

**Q: 提示「放置符号失败」或 `symbol 'LCSC_KICAD:xxx' not found`？**
A: 最常见原因是**首次安装/升级插件后没有完全退出并重启 KiCad 11**，导致新写入的全局库表未加载——重启 KiCad 后即可正常放置。若重启后仍失败，再检查是否曾手动装过 PyPI 的 `kicad-python 0.9.3`（缺 `PageSettings`，需卸载），并确认 `%APPDATA%\kicad\11.0\sym-lib-table` 中 `LCSC_KICAD` 条目对应的 `.kicad_sym` 文件存在。

**Q: 3D 预览显示破面或不显示？**
A: 该元件可能没有 STEP 数据；可点「保存符号+封装+3D」后由 KiCad 自行生成。通孔焊盘现在会显示连接顶层与底层的镀铜孔壁圆柱，顶层/底层焊盘分开显示。

**Q: 如何切换界面语言和价格币种？**
A: 默认根据系统语言自动选择：中文系统显示简体中文并使用中国站人民币价格；非中文系统显示 English 并使用英文站美元价格。也可以点「库设置」在「语言」中手动选择，插件窗口会立即按新语言重新打开。

**Q: 搜索双关键词（如 `3914 sot363`）搜不到？**
A: 立创商城本身不支持这种组合搜索，可直接用型号或 C 编号搜索。

---

## 开发

入口 `lcsc_action.py:main`，采用 IPC 插件运行时。修改源码后重开插件即可热重载。

```bash
pip install -r requirements.txt
```

---

## 许可

MIT License，详见 [LICENSE](LICENSE)。
