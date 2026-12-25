# growth-film · 成长短片

[English](README.md)

把家里的照片库做成一部孩子的成长短片：在自己的 Mac 上找出有孩子的照片和视频，按月龄帮你挑出好的，
再按分镜渲染成横屏完整版和竖屏精简版。

## 三个部分

| 文件夹 | 作用 | 能否单独用 |
|---|---|---|
| `film/` | 用 [Remotion](https://www.remotion.dev) 把 `storyboard.json` 渲染成视频 | 能 |
| `review/` | 本机网页：认出哪几组脸是孩子，划掉或标星照片 | 需要 `index.db`，也可以用自带的假数据 |
| `pipeline/` | 建索引、认脸、打分、截视频片段、拼缩略图表 | 需要威联通 QuMagie 的数据库 |

三部分靠 `index.db` 和 `storyboard.json` 衔接，格式见 [docs/contracts.md](docs/contracts.md)。
分镜由你自己写，也可以把缩略图表给 AI 看，让它起草。

安装、试跑、环境变量和使用步骤见[英文说明](README.md)。

## 隐私

- 原图只读。认脸、打分、语音转写都在本机完成。
- 只有 `$GF_DATA/sheets/` 是准备给云端 AI 看的。给之前请自己先看一遍，隐私画面的过滤只是猜测，会漏。
- 不要把 `GF_DATA` 提交到 git。公开成片前，先问过照片里的人。

## 限制

- 只支持 macOS。匹配阈值、每月张数、四个生日都写死在代码里，换一个照片库可能要调。

## 许可

代码用 [MIT](LICENSE)。Remotion 有[自己的许可](film/LICENSE-NOTES.md)，只对个人和小公司免费。
字体霞鹜文楷用 [SIL OFL 1.1](film/public/fonts/OFL.txt)。仓库不含模型。
