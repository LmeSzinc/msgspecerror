# AI 操作手册 #2：提取 msgspec 源码

从 msgspec 源码提取各个版本 `_core.c` 文件，来让未来编写代码的 AI 更方便地参照源码，不需要每次使用 git 命令翻找历史文件。

## 目的

`msgspeccore/` 目录保存了 msgspec 各个版本的 `_core.c` 源文件，按版本号分目录存放：

```
msgspeccore/
├── 0.18.6/_core.c
├── 0.19.0/_core.c
├── 0.20.0/_core.c
├── 0.21.0/_core.c
├── 0.21.1/_core.c
├── 0.22.0/_core.c
└── 0.23.0/_core.c
```

当需要追踪新版本或补全缺失版本时，执行以下流程。

---

## 流程

### 1. 拉取最新标签

`msgspecsource` 是 `https://github.com/msgspec/msgspec` 的 git 子模块。
进入子模块目录并拉取最新标签：

```bash
cd msgspecsource
git fetch --tags origin
git tag --list --sort=-version:refname
```

输出示例：

```
0.21.1
0.21.0
0.20.0
0.19.0
0.18.6
...
```

### 2. 比对已存在的版本

查看 `msgspeccore/` 下已有的版本目录，与上游标签做比对，找出缺失或需要更新的版本。

### 3. 定位需要提取的版本

对于每个目标版本，切换到对应标签：

```bash
git checkout tags/{version}
```

例如：

```bash
git checkout tags/0.22.0
```

`_core.c` 源码位于：

```
msgspecsource/src/msgspec/_core.c
```

### 4. 复制到目标目录

在 `msgspeccore/` 下创建版本子目录并复制文件：

```bash
mkdir -p ../msgspeccore/{version}
cp src/msgspec/_core.c ../msgspeccore/{version}/_core.c
```

例如：

```bash
mkdir -p ../msgspeccore/0.22.0
cp src/msgspec/_core.c ../msgspeccore/0.22.0/_core.c
```

### 5. 把子模块留在 main 分支的发布提交上

msgspec 的 release PR 是 squash 合并进 main 的，标签指向的提交本身就在 main 上，
没有单独的 merge commit。提取完毕后不要停留在 tag 上（那是 detached HEAD），
而是把本地的 main 快进到该发布提交再切过去：

```bash
cd msgspecsource
git checkout main
git merge --ff-only tags/{version}
```

如果本地 main 已经领先于发布提交，`--ff-only` 不会生效，此时用
`git branch -f main tags/{version}` 把本地分支指到发布提交后，再 `git checkout main`。
无论哪种情况，结束时 `git rev-parse HEAD` 必须等于 `git rev-parse tags/{version}`，
且 `git rev-parse --abbrev-ref HEAD` 必须输出 `main`。

---

## 完整示例

以提取 msgspec v0.22.0 为例：

```bash
cd msgspecsource
git fetch --tags origin
git checkout tags/0.22.0
mkdir -p ../msgspeccore/0.22.0
cp src/msgspec/_core.c ../msgspeccore/0.22.0/_core.c
git checkout main
git merge --ff-only tags/0.22.0
cd ..
git add msgspeccore/0.22.0/_core.c
git commit -m "add msgspec 0.22.0 _core.c"
```

---

## 注意事项

- 不要直接修改 `msgspeccore/` 下的 `_core.c`，它们是上游的原始副本。
- 确保复制后检查文件是否为空或损坏，可以用 `wc -l` 确认行数。
- 如果子模块尚未初始化，先执行 `git submodule update --init msgspecsource`。
- 子模块的版本标签不包含 `v` 前缀（如 `0.22.0` 而非 `v0.22.0`）。
