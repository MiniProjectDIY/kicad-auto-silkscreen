# Auto Silkscreen — KiCad 丝印位号自动摆放

[English](README.md) | **中文**

基于 KiCad 官方 IPC API（`kicad-python` / `kipy`），按规则自动摆放丝印位号：
优先放在 courtyard 上方，其次左、右、下；避开焊盘、过孔、其他元件 courtyard、
已有丝印、其他位号和板框。所有改动作为**一次撤销步骤**提交，Ctrl+Z 可整体回退。

> 状态：已在 Windows 和 Linux（Debian 13，虚拟显示器）的 KiCad 10.0.9 上用真实的板子（231 个封装）测试过，
> 在 macOS（Apple 芯片）的 KiCad 10.0.9 上也能正常运行。
> 第一次使用前请备份 PCB，或者先用 `--dry-run --preview` 看效果。

## 快速上手

1. **安装**：在 KiCad 主窗口打开 **扩展内容管理器**，搜索“Auto Silkscreen”，点 **安装**，再点 **应用挂起的更改**。
2. **打开 KiCad API**：**设置 → 偏好设置… → 插件**，勾选 **启用 KiCad API**，然后重启 KiCad。
3. **在 PCB 编辑器里打开板子**：第一次要联网等一分钟左右，KiCad 会下载插件需要的东西，下载完按钮才会出现。
4. **点顶部工具栏最右端的 R? 按钮**，再点 **Auto-place references**（自动摆放位号）。

![Auto Silkscreen 的按钮是 R? 图标，在 PCB 编辑器顶部工具栏的最右端](docs/toolbar-button.png)

只想摆一部分位号，就先选中那些元件。结果不满意，按一次 Ctrl+Z 就全部还原。
插件界面默认是英文，可以[换成中文](#界面语言)。

插件不在右键菜单里，也不在 工具 → 外部插件 里：KiCad 只在那里列出旧式插件。

### 找不到按钮

**1. 点工具栏末尾的小箭头。** 按钮太多放不下时，KiCad 会把最后几个收进工具栏最右端的小箭头里。点开它，或者把窗口拉宽。

![点工具栏最右端的小箭头，会列出被收起的按钮，Auto Silkscreen 就在里面](docs/toolbar-overflow.png)

**2. 看插件列表**：**设置 → 偏好设置… → PCB 编辑器 → 插件**。

- 列表里有 Auto Silkscreen：勾选 **显示按钮**。把不常用的插件取消勾选，可以给工具栏腾出位置。
- 列表里没有：先确认 KiCad API 已经打开（上面第 2 步）。已经打开的话，就是 KiCad 没能建好这个插件的 Python 环境
  （每个插件都有一个），而且它不会报错。关闭 KiCad，在下面的位置删除文件夹
  `com.github.miniprojectdiy.kicad-auto-silkscreen`，再启动 KiCad 等一分钟：
  - Windows：`%LOCALAPPDATA%\KiCad\10.0\python-environments\`
  - macOS：`~/Library/Caches/KiCad/10.0/python-environments/`
  - Linux：`~/.cache/kicad/10.0/python-environments/`

**3. 还是没有**：关闭 KiCad，打开它的日志再启动。Windows 在命令提示符里运行（KiCad 装在别处就改一下路径）：

```bat
set KICAD_ALLOC_CONSOLE=1
set KICAD_ENABLE_WXTRACE=1
set KICAD_FORCE_CONSOLE_TRACE=1
set WXTRACE=KICAD_API
"C:\Program Files\KiCad\10.0\bin\kicad.exe"
```

Linux 在终端里运行：

```bash
KICAD_ENABLE_WXTRACE=1 WXTRACE=KICAD_API kicad
```

然后[提交 issue](https://github.com/MiniProjectDIY/kicad-auto-silkscreen/issues)，贴上含有 `kicad-auto-silkscreen`、
`pip stderr` 或 `ERROR` 的几行。贴之前先去掉路径里的用户名。

## 环境要求

- KiCad 10，并勾选 **设置 → 偏好设置… → 插件 → 启用 KiCad API**
- Python 3.9+，`kicad-python >= 0.8`

0.18.1 及更早的版本叫 Silk Placer。KiCad 会把新名字当成另一个插件：如果设置过「所有工程」，先把旧插件文件夹里的
`config.json` 复制到新的，再在扩展内容管理器里卸载 Silk Placer。

## 两种用法

### A. 作为 KiCad 插件（工具栏按钮）

**推荐：从扩展内容管理器安装**，见[快速上手](#快速上手)。

**或者安装下载的包**，例如新版本还没进扩展内容管理器时：

1. KiCad 主窗口 → 扩展内容管理器 → 「从文件安装…」，选
   [GitHub Release](https://github.com/MiniProjectDIY/kicad-auto-silkscreen/releases) 里的
   `auto-silkscreen-pcm-<版本>.zip`（不是源码 zip）。也可以自己打包：
   `python tools/build_pcm.py`，生成在 `release/` 里。
2. 重启 PCB 编辑器。KiCad 会在后台建虚拟环境并安装 `requirements.txt`，第一次可能要等一会儿。

**或者手动安装**：把 `src/` 里的内容复制到插件目录下的一个子文件夹：
- Windows：`文档\KiCad\<版本>\plugins\auto-silkscreen\`
- macOS：`~/Documents/KiCad/<版本>/plugins/auto-silkscreen/`
- Linux：`~/.local/share/kicad/<版本>/plugins/auto-silkscreen/`

装好后，顶部工具栏的最右端有一个 **Auto Silkscreen** 按钮（[找不到？](#找不到按钮)），点击后在鼠标处弹出菜单：

- **自动摆放位号**
- **找回隐藏的位号…**：找回被隐藏、或被移到其他层的位号（见下文）
- **放不下的位号…**：逐个查看上次没找到位置的位号，并在板上选中挡住它们的器件
- **设置…**（见下文「设置」）
- **查看上次运行日志**

**处理范围自动判断**：选中了元件（选封装、它的位号文字或焊盘都行）就只处理选中的，
什么都没选就处理全板。菜单第一行会显示这次的范围，例如「已选中 3 个元件 → 只处理选中的」。
如果选中的只有板子自己的文字、没有元件，就不做任何改动。

> KiCad 的 `plugin.json` 没有下拉菜单，IPC 插件每个动作只能是一个工具栏按钮，所以菜单是插件自己弹出的。
> 三个功能也各自注册成了插件动作，默认不显示按钮；想要单独的按钮，可以在
> 设置 → 偏好设置… → PCB 编辑器 → 插件 里勾选。

运行结束（或出错）会弹一个小窗口显示结果。插件安装目录里会留下：
- `last_run.log`：每一步的耗时、选中了什么、用了哪些设置、摆放报告；出错时有完整的错误回溯。日志始终是英文
- `last_board.json`：本次读到的板子快照，可以用 `--from-snapshot` 离线复现问题

> KiCad 9/10 不会把 `plugin.json` 里的 `args` 传给 Python 插件，所以每个动作各有一个入口脚本。

### 界面语言

默认是英文。要换成中文，打开 **Settings…**，在右上角的 **Language** 里选「中文（简体）」。
对所有工程生效，下次打开窗口时起作用。下文的菜单和选项都用中文界面里的名称。

### B. 命令行（推荐调试时用）

KiCad 打开 PCB 并启用 KiCad API 后：

```bash
pip install kicad-python
cd kicad-auto-silkscreen/src

python -m auto_silkscreen --dry-run --preview out.svg   # 只计算，出 SVG 预览，不改板
python -m auto_silkscreen                               # 有选中只处理选中的，否则全板
python -m auto_silkscreen --all                         # 忽略选中，处理全板
python -m auto_silkscreen --selection                   # 必须有选中，否则报错
python -m auto_silkscreen --dump board.json             # 导出板子快照，用于离线调算法
```

离线（不需要 KiCad）：

```bash
cd kicad-auto-silkscreen
python tests/synth_board.py demo.json               # 生成合成测试板
python -m pytest -q tests                           # 窗口的测试需要 wxPython（Linux 下用 xvfb-run）

cd src
python -m auto_silkscreen --from-snapshot ../demo.json --preview out.svg
```

常用参数：`--config FILE`、`--ignore-vias`、`--side top|bottom|both`、`--orientation follow|auto|horizontal|keep`、
`--order area_desc|area_asc|position|ref|constrained`、`--strategy NAME`、`-v`。

## 摆放规则

成排、成列的同类器件最先处理（`place_rows`，默认开）：位号按器件的顺序作为一条整体摆放，依次尝试：

- 紧挨各自的器件，全部在同一侧并对齐。很长的一排可能分成几段，尽量在器件大小或间距变化的地方断开；空隙很窄时，个别位号可以偏离对齐线最多 0.05 mm
- 依次排在这一排的某一端之外
- 其他器件都摆好之后，一起挪到附近的空地，最远 `group_max_gap`

如果并排的同类器件，位号被拆到三处或更多、又有离得远的，或者一排里到最后还有位号放不下，就重新摆一次：
这些位号按器件顺序一起排到这一排的两端之外，挡路的位号让开，比如换到自己器件的另一侧（最多 `push_max` 个）。
只有涉及的位号全都有位置，才采用这个结果。

单独摆更好的那些排，以及其余所有元件，按下面的步骤处理（默认按 courtyard 面积从大到小，大件先占好位置）：

1. 在 courtyard 外框周围生成候选位置（离 courtyard 0.5 mm 以内按 0.05 mm 细分，再往外按 `gap_step`）：
   方向（上 → 左 → 右 → 下；竖长的器件转 90° 变成 左 → 上 → 下 → 右）× 文字角度（沿器件的长边；SOT-23-6 这类接近正方形的器件优先水平；`follow_fallback` 打开时另一方向作为最后手段）
   × 间距圈（0.05 mm 起，每 0.2 mm 一圈，最远 1.5 mm；空间紧张时可以更近，直到压进自己的 courtyard，深度以 `courtyard` 间距允许的为限）× 沿边滑动（0, ±0.2, ±0.4 … 最多半边长）
2. 每个候选按代价打分：`方向序号×1.0 + 额外间距×1.5/mm + 滑动×0.8/mm`，方形器件用竖排再加 4.0。
   竖长器件的左和右、方形器件的上和下几乎同等。紧贴别的器件或位号的位置容易看错，最多再加 2.0（`w_near`）
3. 取代价最低、通过碰撞检查和**归属检查**的位置，写入索引作为后续元件的障碍物。归属检查（`legibility`，默认开）：
   - 就近：位号到自己器件 courtyard 的间隙，不能比到其他有位号的器件（courtyard 去掉允许侵入的部分）大出 0.05 mm 以上（`assoc_tolerance`）
   - 顺序：上下相邻、位号又在同一列的器件，位号的上下顺序必须和器件一致；左右相邻同理
   宁可摆不上，也不摆到会让人误读的位置
4. 第一轮摆完后，没摆上的元件再到远处找一轮（`far_search`，默认开，最远 5 mm，加上四个角、不限制滑动）。
   这一轮在其他元件都摆好之后才做，所以不会抢走别人近处的位置
5. 还没摆上的，放宽间距再试一轮（`relax_on_fail`，默认开：courtyard 允许侵入 0.35 mm，丝印/位号间距 0.08 mm；
   焊盘、过孔、板框和归属规则不放宽）
6. 仍找不到位置的按 `on_fail` 处理。选「保持原位置」时，如果原位置本身会造成误读（离别的器件更近，
   比如上次运行留下的交叉位置），按 `on_fail_misleading` 处理：默认原地不动，但不算障碍物、不会挤走摆对了的邻居，
   结果窗口里列为「需要手动调整」；也可以选隐藏。
   `on_fail` 可选：`keep` 原地不动（默认）/ `hide` 隐藏

全部摆完后，位置不理想的位号会再找一次：别的位号让出来的位置，以及窄到按步长搜索会漏掉的空隙。

如果还有位号离器件超过 2.5 mm，或者没摆上，就把周围的位号也一起拿起来，按多种不同的顺序重新排布（`compact_crowded`，默认开）。
这时位号可以像几行文字一样叠放，顺序和器件一致，即使其中某个离邻居比离自己的器件更近。新的排布明显更好才采用。

障碍物与各自间距（`clearance`，mm）：

| 类型 | 来源 | 默认间距 |
|---|---|---|
| pad | 有阻焊开窗的焊盘（按开窗所在的面；范围 = 焊盘 + 阻焊扩展）。盖油、没有开窗的焊盘当作走线，不避让；NPTH 孔两面都避让。有些板厂要求更大的间距，否则靠近焊盘的笔画会被裁掉 | 0.05 |
| via | 过孔（双面） | 0.10 |
| courtyard | 元件 courtyard（含自身）；默认允许侵入 0.25 mm。焊盘全部盖油的封装（如 net tie）不避让 | -0.25 |
| silk | 封装丝印线条、Value 等可见字段、板级丝印图形和文字（文字按实际笔画计算） | 0.15 |
| ref | 已摆好或不移动的位号 | 0.15 |
| mask | 板级阻焊开窗图形 | 0.15 |
| edge | Edge.Cuts（按 1 mm 小段离散，异形板和内部开槽也能避开） | 0.30 |

`courtyard` 的间距可以设成负数（如 `-0.2`），允许位号压进相邻元件 courtyard 的
留边区；或在 `ignore_kinds` 里加 `"courtyard"` 完全忽略。

不处理的位号：不可见的、不在丝印层的（例如已挪到 Fab 层）、未启用的那一面、
`skip_locked=true` 时锁定的封装。这些位号保持原样，并作为障碍物参与避让。
多个元件共用的重复位号也不处理，结果窗口会列出来，方便改正。

摆放失败、保持原位置的位号同样算障碍物：如果已经摆好的位号和它重叠，会被拆掉重摆
（最多 6 轮）；轮数用完仍冲突的，也改为保持原位，保证不会留下新的重叠。结束后的复检也会把留在原位的位号算进去。

阻焊扩展的来源，优先级从高到低：焊盘自己的设置 → 封装的设置 → 板子设置（Board Setup →
Solder Mask/Paste）。板子设置通过读取板文件文本获得（IPC API 目前没有直接接口），读不到时按 0。
设计里阻焊扩展为 0、由板厂自行外扩时，可以在设置里填「阻焊扩展至少按」。

想让每次自动摆放都顺带统一字体：在设置窗口「字体」页勾选「自动摆放时统一为此字体」（单独的批量改字号功能已移除，用 KiCad 自带的“编辑文本和图形属性”即可）。

文字尺寸按实际笔画（墨迹）计算，和 KiCad 丝印 DRC 一致；KiCad 的 GetTextExtents 返回的是排版框
（含下降部和行高余量，0.8 mm 字测出来约 1.46 mm 高），只在取不到笔画时作为后备。

## 找回隐藏的位号

把被隐藏、或者被移到其他层（Fab、User 层、另一面的丝印……）的位号一次性找回来。
它不是用来撤销自动摆放的，要撤销请在 PCB 编辑器里按 Ctrl+Z。

- 范围同样是「有选中就只处理选中的，否则全板」。窗口里逐个列出找到的位号和原因，可以逐个取消
- 默认排除焊盘全部盖油的器件（如 net tie），它们的位号通常是故意隐藏的
- 找回 = 设为可见，并移回所在面的丝印层（顶层 F.Silkscreen，底层 B.Silkscreen）
- 默认勾选「找回后自动摆放这些位号」，找回和摆放是同一个撤销步骤
- KiCad 的封装位号字段是必需字段，不能真正删除；「删掉」一般就是被隐藏或移了层，这里都能找回

命令行（在 `src/` 里运行）：`python restore.py --no-dialog [--include-masked] [--no-place] [--all|--selection]`

## 设置

从菜单选 **设置…**，打开设置窗口：

- **保存到**：「当前工程」只影响这块板，「所有工程」改的是插件默认值。
  工程设置覆盖插件默认值；文件里只存与上一层不同的项，所以以后改插件默认值，
  没单独设置过的工程也会跟着变。
- **界面语言**（右上角）：不管「保存到」选哪个，都对所有工程生效
- **常规**页：避让过孔、处理哪一面、方向优先级（勾选 + 上移/下移排序）、文字方向、
  放不下时怎么办、跳过隐藏位号、已合规的位号不移动
- **间距**页：位号离 courtyard 的间距圈和滑动范围，到各类障碍物的最小间距
- **字体**页：位号字高 / 字宽 / 线宽，以及「自动摆放时统一为此字体」
- **高级**页：处理顺序、竖排角度、超大 courtyard 阈值、代价权重、放不下时的各种处理、跳过锁定的封装
- **恢复默认**：恢复成上一层的值（工程 → 插件默认值，插件默认值 → 内置默认值），界面语言不变

设置窗口用的是 KiCad 自带的 wxPython（KiCad 建插件环境时带 `--system-site-packages`，不需要另装）。

### 设置文件（一般不用手动改）

窗口保存的就是下面两个 JSON 文件，按顺序叠加，后面的覆盖前面的：

1. 内置默认值
2. 插件目录的 `config.json`：所有工程（PCM 更新插件时会保留它）
3. 工程目录的 `auto_silkscreen.json`（和 `.kicad_pro` 放一起）：只对这块板。0.19.0 之前的 `silk_placer.json`
   仍然有效，下次保存设置时会换成新文件
4. 命令行参数，如 `--ignore-vias`、`--orientation`

命令行 `--config FILE` 会替代第 2、3 层。拼错的键会直接报错。窗口里没有的项
（例如 `ignore_kinds`、`strategy`）手写进文件后，用窗口保存也会原样保留。

| 键 | 说明 |
|---|---|
| `language` | 界面语言：`en`（默认）或 `zh_CN`。只在插件目录的 `config.json` 里有效，工程文件里的会被忽略 |
| `strategy` | 摆放算法，目前只有 `rule` |
| `order` | 处理顺序：`area_desc` / `area_asc` / `position` / `ref` / `constrained`（空间最少的先放） |
| `directions` | 方向优先级，可用 `top bottom left right top_left top_right bottom_left bottom_right` |
| `gap`, `gap_step`, `max_gap` | 离 courtyard 的间距圈 |
| `legibility`, `assoc_tolerance` | 防止位号归属混淆（默认开），就近判断容差（默认 0.05 mm） |
| `relax_on_fail`, `relax_courtyard`, `relax_silk` | 放不下时放宽间距再试一轮（默认开），放宽后的 courtyard / 丝印间距 |
| `on_fail_misleading` | 放不下且原位置会造成误读时：`keep`（默认，原地不动、不挤走别人、提示手动调整）/ `hide` |
| `fine_step`, `fine_range` | 离 courtyard 多近以内用细步长（默认 0.05 mm 步长、0.5 mm 范围） |
| `align_labels`, `align_extra_cost` | 并排的器件，位号摆在同一侧（默认开）；和同排不一致的位号会改到同排的那一侧，挡路的位号让开，代价最多增加 `align_extra_cost`（默认 2.5） |
| `group_far`, `group_companions`, `group_max_gap` | 挨在一起都放不下的元件，把位号成组摆到附近一块空地，排列和器件一致；夹在中间本来放得下的小器件一起带过去（默认开），空地最远离开器件 6 mm；`place_rows` 整条挪开时也用这个上限 |
| `place_rows` | 同一排器件的位号作为一条整体摆放（默认开，见上文）。`keep_existing_if_valid` 打开时不起作用 |
| `far_search`, `far_max_gap` | 没摆上的元件再到远处找一轮（默认开），最远间距（默认 5 mm） |
| `compact_crowded` | 有位号离器件超过 2.5 mm 或没摆上时，把这一片的位号重新排布（默认开，见上文） |
| `slide_step`, `slide_extra`, `max_slide` | 沿边滑动步长；默认最多滑到半边长，`slide_extra` 额外放宽，`max_slide` 是硬上限（默认 5 mm，限制大元件的计算量） |
| `orientation` | `follow`（默认，跟随器件：文字沿长边，接近正方形的器件用水平文字）/ `auto`（水平优先）/ `horizontal` / `keep`（保持原角度） |
| `follow_fallback` | `follow` 时，同方向所有位置都放不下才允许改用另一方向，默认 false（不允许） |
| `square_ratio` | `follow` 时，courtyard 长宽比小于此值的器件（圆形测试点、SOT-23-6、多数 IC）算作方形：优先水平，也允许竖排，默认 1.35 |
| `rotate_directions` | `follow` 时，竖长器件的方向优先级转 90°（上→左、左→上、右→下、下→右），位号贴着长边，默认 true |
| `vertical_angle` | 竖排角度，默认 90（从下往上读） |
| `w_direction`, `w_gap`, `w_slide`, `w_vertical` | 代价权重；`w_vertical`（默认 0.6）只用于 `auto` |
| `w_square_vertical` | `follow` 时，方形器件用竖排文字的代价（默认 4） |
| `w_near` | 紧贴别的器件或位号的代价（默认 2，0 = 不考虑） |
| `pad_include_mask`, `mask_expansion_min` | 焊盘按阻焊开窗计算（默认开）；阻焊扩展至少按多少 mm（默认 0） |
| `avoid_vias` | 默认 true。设为 false 时位号可以压在过孔上（过孔塞孔/填充/盖油的工艺），过孔不再参与避让 |
| `clearance`, `ignore_kinds` | 见上表；`ignore_kinds` 可写任意障碍类型，如 `["courtyard"]` |
| `edge_piece_len` | 板框和丝印线条的离散段长 |
| `max_courtyard_ratio` | courtyard 超过板面积这个比例的元件（外壳、屏蔽罩之类）不当作障碍物，默认 0.3 |
| `sides` | 处理哪一面 |
| `skip_hidden`, `skip_locked` | 跳过隐藏位号 / 锁定封装 |
| `protect_footprints` | KiCad 只接受重写整个封装时，跳过位号以外也会被改动的封装（默认 true） |
| `normalize_justify` | 移动后的位号统一改为居中对齐（推荐保持 true） |
| `on_fail` | `keep` / `hide` |
| `ref_text_height`, `ref_text_width`, `ref_text_thickness` | 位号字体（mm） |
| `resize_on_place` | 自动摆放时把位号统一成上面的字体（默认 false） |
| `strategy_options` | 交给具体算法的参数，例如 `{"keep_existing_if_valid": true}`：已经合规的位号不动，只修有问题的 |

## 打包与发布

两个脚本只用 Python 标准库。Windows 上如果 `python` 打不开，换成 `py`。

只打包，生成 `release/auto-silkscreen-pcm-<版本>.zip`，用于「从文件安装…」：

```bash
python tools/build_pcm.py
```

发布到 GitHub Release（需要 git 和 `gh`，先运行一次 `gh auth login`）：

1. 改 `src/auto_silkscreen/__init__.py` 里的 `__version__`，提交并推送
2. `python tools/release.py`：检查并打包，不改动 GitHub，会列出还差什么
3. `python tools/release.py --publish`：创建 Release `v<版本>` 并附上安装包

更新内容默认取上次发布以来的提交标题，也可以用 `--notes "…"` 自己写。有未提交的改动、
提交还没推送、版本已经发布过，都会拒绝发布。当前 Python 装了 pytest 时会先跑测试，没装会提示未运行；
装了 `jsonschema` 时会按 KiCad 的 schema 校验清单。

`release/` 不进 git，发布过的安装包都附在 GitHub Release 上。

### 提交到 KiCad 官方仓库

扩展内容管理器默认列出的是 https://gitlab.com/kicad/addons/metadata 里的插件。能自动检查的
[规则](https://dev-docs.kicad.org/en/addons/) 都在 `tests/test_package.py` 里；另外 GitHub 仓库必须公开，并打开 Issues。
每个版本的步骤：

1. 发布 GitHub Release（见上文）
2. 在 GitLab 上 fork 元数据仓库，clone 下来，新建一个分支（不要用 `main`，否则有些检查不起作用）
3. `python tools/pcm_submit.py --to <clone 的文件夹>`：下载已发布的安装包，把 `metadata.json` 和图标写到
   `packages/com.github.miniprojectdiy.kicad-auto-silkscreen/`
4. 提交并推送。GitLab 流水线通过后，`build` 任务的日志里有一个临时仓库的地址：加到扩展内容管理器里，从那里安装试用
5. 提交合并请求

官方仓库里的安装包不能再改，每次修复都要发新版本。

## 代码结构与扩展接口

```
README.md, README.zh-CN.md
docs/                  README 里的图片
src/                   KiCad 里插件目录的全部内容
  plugin.json          插件清单
  menu.py, place.py, restore.py, settings.py   插件动作的入口（只有 menu 默认显示按钮）
  main.py              通用入口
  requirements.txt, config.example.json, icon-*.png
  auto_silkscreen/
    geometry.py        Rect、旋转、线段/圆弧离散（纯几何，无依赖）
    model.py           BoardModel / Part / Obstacle / Placement，可存取 JSON 快照
    spatial.py         SpatialIndex 接口 + GridIndex 实现（可换 R-tree）
    config.py          PlacerConfig
    engine.py          run()：选零件 → 建索引 → 成排摆放 → 调策略 → 独立复检 validate()
    rows.py            成排、成列的器件，位号整条摆放
    compact.py         拥挤区域：位号一起拿起来重新排布
    strategies/
      base.py          PlacementStrategy、CollisionChecker、PlacementContext、注册表
      rule_based.py    RingCandidateGenerator + RuleBasedStrategy
    kicad_io.py        KiCad ↔ BoardModel，唯一依赖 kipy 的模块
    api_owner.py       检查应答的是不是启动插件的那个 KiCad（Windows）
    preview.py         SVG 调试预览
    progress.py        长时间运行时的进度
    settings_store.py  设置分层读写（插件默认 / 工程），只存差异
    i18n.py, locales/  界面语言和翻译
    gui.py             wxPython 窗口，设置窗口由 FIELDS 表生成
    cli.py             命令行 / 插件入口
    menu.py            工具栏按钮的弹出菜单
tests/
tools/
  build_pcm.py         打 PCM 安装包，并按 KiCad 官方 schema 校验 metadata.json 和 plugin.json
  release.py           检查、打包并创建 GitHub Release
  pcm_submit.py        生成提交到 KiCad 官方仓库的文件
  make_icons.py        绘制图标（需要 Pillow）
  schemas/             KiCad 的 pcm.v1 / pcm.v2 / api.v1 schema
release/               打好的安装包（不进 git）
```

### 新增一种语言

代码里的界面文字一律写英文（`tr("…")`），英文原文就是翻译的键。把
`src/auto_silkscreen/locales/zh_CN.json` 复制成 `<语言代码>.json`，`name` 改成该语言自己的名称，再翻译各条的值，
设置窗口里就会出现这个语言。`tests/test_i18n.py` 会列出漏翻的和不再使用的条目。

### 新增一个算法

算法和 KiCad 完全解耦：策略只接触 `BoardModel`，所以新算法可以拿 `--dump`
导出的真实板子快照离线反复跑，用 `--preview` 看结果，`engine.validate()` 会独立
复检所有重叠，适合做回归测试。

插件目前只自带一个算法 `rule`（`strategies/rule_based.py`）。下面是自己写新算法的骨架。
要继承 `RuleBasedStrategy`，因为成排摆放、复查等后续步骤还会用到它的其他方法（`place_one`、`squeeze_in`、`total_cost`、`generator`）：

```python
# src/auto_silkscreen/strategies/my_strategy.py
from .base import register
from .rule_based import RuleBasedStrategy

@register("my_strategy")
class MyStrategy(RuleBasedStrategy):
    def place(self, ctx, parts):
        gen = self.generator                        # 复用候选生成
        ...                                         # ctx.checker.check(rect, side) 做碰撞
        ...                                         # ctx.commit / ctx.uncommit 支持拆了重摆
        return placements
```

然后在 `strategies/__init__.py` 里 `from . import my_strategy`，配置里写
`"strategy": "my_strategy"` 即可。新算法的参数放在 `strategy_options` 里，想在设置窗口里露出来，
就在 `gui.FIELDS` 里加一行，例如
`FieldSpec("strategy_options.iterations", "Iterations", "float", ADVANCED, "My strategy")`，并补上翻译。处理顺序在 `engine.ORDERINGS` 里加函数，
障碍物类型在 `model.ObstacleKind` 里加枚举并在 `clearance` 给默认值。

## 已知限制 / 后续方向

- 很长的一排中间有障碍时会分成几段，各段可能在不同的侧。
- 贪心为主：只有上面说的几种情况才会拆了重摆，结果依赖处理顺序。只有拥挤区域会整体优化（`compact_crowded`），不是全板。
- 碰撞用轴对齐矩形：非 90° 旋转的元件会偏保守；可换成多边形（shapely）。
- 文字落在板内开槽**内部**不会被识别（只检查开槽边线）。
- 规则区域（rule area）、尺寸标注、丝印层上的铺铜还没作为障碍物。
- 找不到位置时还不会尝试缩小字号。

## 许可证

[MIT](LICENSE)
