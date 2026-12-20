# KiCad 11 立创 / 立创EDA 元件搜索插件

在 KiCad 11 内直接搜索立创商城（LCSC）与立创EDA器件库的元件，可预览、放置到原理图/PCB，或保存为 KiCad 本地符号库、封装库和 3D 模型。

基于 **KiCad 11 IPC API**（`kipy`），不依赖 KiCad 11 起已停用的旧 `pcbnew` SWIG API。搜索无需登录或 API Key。

![插件界面](https://raw.githubusercontent.com/HaydenHu/kicad-lcsc-search/main/resources/icon.png)

---

## 功能

- **双搜索源**：立创商城（含库存、价格）与立创EDA器件库，顶部下拉切换
- **四类预览**：实物照片、3D 模型、符号、封装同屏显示（田字布局，双击实物/3D 可放大占满预览区）
- **IPC 交互放置**：选中元件点「放置到原理图 / PCB」，元件吸附到鼠标指针，在编辑器中单击放下（`R` 旋转，`Esc` 取消）
- **保存本地库**：符号库 `.kicad_sym`、封装库 `.pretty/`、3D 模型 `.3dshapes/`，自动加入 KiCad 全局库表
- **排序与多选**：点击「库存」「价格」列标题切换升/降序；列表支持多选，可批量放置、保存、打开页面
- **3D 模型**：使用立创 STEP 数据，软件光栅化渲染，无需外部 3D 引擎

---

## 安装

### 方式一：插件管理器（推荐）

1. 下载最新版 `kicad-lcsc-search-1.0.0-pcm.zip`
2. KiCad → 工具 → 插件和内容管理器 → 从文件安装 → 选择该 zip
3. 按提示重启 KiCad

### 方式二：手动安装

把 `com_lcsc_kicad_search` 文件夹放到 KiCad 插件目录：

| 系统 | 路径 |
|---|---|
| Windows | `%APPDATA%\kicad\11.0\3rdparty\plugins\` |
| macOS | `~/Library/Application Support/kicad/11.0/3rdparty/plugins/` |
| Linux | `~/.config/kicad/11.0/3rdparty/plugins/` |

**注意**：`kipy` 由 KiCad 11 自带，无需安装；其余依赖（wxPython、easyeda2kicad、protobuf、pynng、zstandard）由 KiCad 在首次运行时自动安装到插件独立 venv。`requirements.txt` 默认配置了清华 + 阿里镜像，国内网络可直接安装。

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

### 库设置

点「库设置」可配置：

- **KiCad 库根目录**：保存库文件的路径
- **库昵称**：生成库的前缀（LIB_ID 前缀）
- **原理图初始位置**：放置符号的起始坐标（mm）

---

## 常见问题

**Q: 打开插件没反应 / 提示缺依赖？**
A: 依赖安装是后台进行的，首次使用请等待十几秒。若弹出依赖缺失窗口，按窗口里的命令手动安装即可（已带国内镜像参数）。

**Q: 提示「放置符号失败」？**
A: 早期版本误装 PyPI 的 `kicad-python 0.9.3`（缺 `PageSettings`）会导致此问题。本版本依赖 KiCad 11 自带的 kipy，若曾手动装过该包，请卸载后重启 KiCad。

**Q: 3D 预览显示破面或不显示？**
A: 该元件可能没有 STEP 数据；可点「保存符号+封装+3D」后由 KiCad 自行生成。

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
