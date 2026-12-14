# VOICEVOX ENGINE 对照

- 这是记录，不是规范。下面写的是某个版本的样子，以及当时凭什么这么读，不规定本项目该怎么做。
- 日期：2026-12-14
- 关联：[engine/app 拆分设计](../design/2026-12-08-engine-app-refactor.md)、
  [主流程与架构](../current/pipeline.md)
- 起因：engine 侧的规划参考过 VOICEVOX ENGINE，用一次浅 clone 把它现在的形态记下来，
  便于判断哪些设计值得沿用、哪些是因为负载不同而必须分叉。

## 1. 对象与获取方式

```bash
git clone --depth 1 --single-branch https://github.com/VOICEVOX/voicevox_engine.git references/voicevox_engine
```

- 分支 `master`，commit `526897f6a51d06cb1b8de33fab1b25989aba0154`（2026-12-12）。
- 落盘 5.9 MiB，`references/` 已进 `.gitignore`，不参与构建与检查。
- 网络：直连 clone 约 30 到 50 KiB/s 且会中断；走本机 `http://127.0.0.1:17890` 代理
  实测 4.5 MiB/s 一次完成。另外 `curl` 直连会报 `CRYPT_E_REVOCATION_OFFLINE`
  （schannel 吊销列表拿不到），需要 `--ssl-no-revoke`；git 不受这个影响。

下文提到文件路径时，除特别说明外都相对 `references/voicevox_engine/`。

## 2. 规模与工具链

计数方法：对 `voicevox_engine/` 与 `test/` 分别递归统计 `*.py` 的物理行数。

| 位置 | 文件 | 行数 |
|---|---|---|
| `voicevox_engine/`（引擎包） | 57 | 8932 |
| `test/`（单元 + e2e + benchmark） | 82 | 7318 |

- `requires-python == "3.14.9"`，依赖锁到补丁版本（`fastapi==0.159.1`、
  `uvicorn==0.54.0`、`pydantic==2.14.1`）。
- `mypy strict` + `ruff`（numpy 风格 docstring）+ `pytest` + `syrupy` 快照。
- 分布：`app/routers/` 约 1400 行，`tts_pipeline/` 约 1700 行，`core/` 约 1450 行，
  `metas/`、`preset/`、`user_dict/`、`library/`、`setting/` 各自几百行。

## 3. 进程与配置

一个进程：`run.py` 解析参数，构造若干 manager，塞进 `generate_app()`，最后
`uvicorn.run(app)`（`run.py:336-451`）。

配置优先级写在注释里，逐项实现：**CLI > 环境变量 > 设置文件 > 默认值**
（`run.py:386-400`）。环境变量统一 `VV_` 前缀：`VV_HOST`、`VV_PORT`、`VV_USE_GPU`、
`VV_CPU_NUM_THREADS`、`VV_OUTPUT_LOG_UTF8`、`VV_DISABLE_MUTABLE_API`、`VV_PRESET_FILE`。

关键 CLI 开关（`run.py:190-334`）：

| 开关 | 作用 |
|---|---|
| `--host` / `--port` | 监听地址与端口，默认 `localhost:50021` |
| `--use_gpu` / `--no-use_gpu` | 是否用 GPU |
| `--enable_mock` | 不加载 core，用 mock 合成（`dev/core/mock.py`） |
| `--enable_cancellable_synthesis` + `--init_processes` | 起进程池支持可取消合成，默认 2 个进程 |
| `--load_all_models` | 启动时加载全部模型 |
| `--cors_policy_mode {all,localapps}` + `--allow_origin` | CORS 策略，默认 `localapps` |
| `--setting_file` / `--preset_file` | 设置文件与预设文件路径 |
| `--disable_mutable_api` | 关掉改数据的 API |

## 4. API 面

同步资源型，路径没有版本前缀。按类别：

| 类别 | 端点 |
|---|---|
| 合成 | `/audio_query`、`/audio_query_from_preset`、`/synthesis`、`/multi_synthesis`、`/streaming_synthesis`、`/cancellable_synthesis`、`/connect_waves`、`/accent_phrases`、`/mora_data`、`/mora_length`、`/mora_pitch`、`/validate_kana` |
| 歌唱 | `/sing_frame_audio_query`、`/sing_frame_f0`、`/sing_frame_volume`、`/frame_synthesis` |
| 角色 | `/speakers`、`/singers`、`/speaker_info`、`/singer_info`、`/resources/{hash}` |
| 状态类 | `/user_dict` 与 `/user_dict_word` 全 CRUD、`/presets` 全 CRUD、`/downloadable_libraries`、`/install_library`、`/uninstall_library`、`/setting`（GET 出 HTML 页，POST 改配置） |
| 元信息 | `/version`、`/core_versions`、`/engine_manifest`、`/supported_devices`、`/initialize_speaker`、`/is_initialized_speaker`、`/`（门户页） |

三个值得注意的点：

- **query 与 synthesis 分离。** `/audio_query` 返回一份可编辑的 `AudioQuery`
  （accent phrase、音高、语速、音量、前后静音、采样率，见 `voicevox_engine/model.py:16-43`），
  客户端改完再 `POST /synthesis`。兼容承诺也建立在这上面：旧 query 要能 POST 给新引擎
  （`docs/VOICEVOX音声合成エンジンとの連携.md`）。
- **错误形状有两套。** 全局异常处理器回 `{"message": ...}`（422，
  `app/global_exceptions.py:19-28`），中间件回 `{"detail": ...}`（500 / 403，
  `app/middlewares.py:25-28, 86-88`），FastAPI 参数校验又是 `{"detail": [...]}`。
- **同步实现。** 端点多是 `def`（跑在 Starlette 线程池里），`BackgroundTasks` 只用来
  删临时文件，没有 job 表、SSE 或轮询。

## 5. manifest 与多引擎

`engine_manifest.json` 是仓库根的文件，`/engine_manifest` 返回同一份内容加工后的模型。

- 字段：`manifest_version`、`name`、`brand_name`、`uuid`、`version`、`url`、`command`、
  `port`、`icon`（读文件后 BASE64）、`default_sampling_rate`、`frame_rate`、
  `terms_of_service`、`update_infos`、`dependency_licenses`、`supported_features`
  （14 个布尔能力位）。
- 多引擎：各引擎用不同端口并行，编辑器按 manifest 的 `uuid` 绑定 EngineID 并分别管理
  状态与启动参数（`MULTIENGINE_GUIDE.md:8-11`）。分发形态是 `.vvpp` 插件包，编辑器
  解压后按根目录的 `engine_manifest.json` 探路（同文件 `:33-40`）。
- 兼容纪律写在模型文件开头：多引擎环境下客户端的版本可能比引擎新，所以新增字段一律
  Optional，避免客户端因字段缺失崩掉（`voicevox_engine/engine_manifest.py:3-6`）。
- `command` 字段的意义是让启动方知道拉什么可执行文件，这与「编辑器拉起引擎」的能力配套。

## 6. 引擎侧状态与安全

- **状态在引擎侧。** 用户词典、预设、设置（CORS 策略）、已安装音声库、已初始化
  speaker 都归引擎管，落在用户目录的 yaml 或文件里。`--disable_mutable_api` 用一个
  dependency 统一关掉这些写接口（`app/dependencies.py`，`app/routers/user_dict.py:47`）。
- **安全靠三件套。** 默认只监听 `localhost`；CORS 默认 `localapps`，允许 `app://.`、
  localhost 正则、浏览器扩展前缀；再加一层中间件，Origin 不在白名单直接 403
  （`app/middlewares.py:33-88`）。没有鉴权。
- `/setting` 是一个 HTML 设置页（Jinja2 模板，`app/routers/setting.py:40-77`），
  改 CORS 设置后要重启引擎生效。`/` 是门户页。这两个页面让引擎自己解释自己。

## 7. 长任务相关

- **取消**：`/cancellable_synthesis` 预起 N 个进程，请求进来分配一个；客户端断开时把
  对应进程终止（`voicevox_engine/cancellable_engine.py:52-60`，路由在
  `app/routers/tts_pipeline.py:311-338`）。常规路径不提供取消。
- **流式**：`/streaming_synthesis` 返回 chunked WAV，先按已知长度拼好 RIFF 头，再按块
  把 float32 转 16 bit PCM（`tts_pipeline/wav_stream.py`）。
- **批量**：`/multi_synthesis` 接收多份 query，返回 zip。

## 8. 打包、文档与测试

- 打包：PyInstaller（`run.spec`，收 dll、处理 macOS codesign）、Dockerfile（从 release
  下 7z 再 `gosu` 起进程）、`.vvpp` 插件包。
- API 文档：`tools/make_docs.py` 生成并发布到 GitHub Pages，仓库里 `docs/api/` 只留
  `.gitkeep`；运行时也能在 `http://127.0.0.1:50021/docs` 看 OpenAPI 页。
- 测试：`test/unit/` 按模块，`test/e2e/single_api/` **按端点一文件**，`test/benchmark/speed/`
  量合成速度；`--enable_mock` 让整套 e2e 不需要模型。

## 9. 与 karakara-engine 的对照

karakara 侧数字：引擎包 20 文件 2266 行，测试 7 文件 1141 行（同一计数方法）。

| 维度 | VOICEVOX ENGINE | karakara-engine |
|---|---|---|
| 交互模型 | 同步资源型，一次请求一次产物 | 异步 job：`POST /v1/align` 202，轮询或 SSE，结果走 artifact |
| 路径版本 | 无前缀，靠 query 向后兼容承诺 | `/v1` 前缀 |
| 状态 | 词典、预设、设置、音声库都在引擎侧 | 无用户状态，只有内存 job 表与 TTL 临时目录 |
| 发现方式 | manifest 带 uuid、图标、条款、能力位；多引擎按端口并行 | manifest 带 `api_version`、`capabilities`、`defaults`；app 手填 URL，单实例 |
| 错误形状 | 两套混用 | 统一 `{code, message, detail, remediation}` |
| 安全 | CORS 白名单 + Origin 拦截 + 关 mutable API | 只监听回环 + `aligner_url` 的 host 白名单 |
| 取消 | 进程池，客户端断开即杀 | 协作式 token；远端推理只能等超时 |
| 进度 | 无（单次合成是秒级） | SSE 阶段与行级进度 |
| 打包 | PyInstaller / Docker / VVPP | 未打包，wheel + 独立 uv project |

## 10. 判读

为什么分叉：负载不同。对齐是分钟级任务，必须能看进度、能取消、能换机器；单句合成是
秒级，同步请求最简单。VOICEVOX 面向的是「编辑器 + 多个第三方引擎」的生态，所以 manifest
要带 uuid 与能力位，引擎要能装库、改词典；karakara 面向的是本地单机工作流，工程状态在
app 里，引擎只做计算。

值得借鉴的地方（按性价比排）：

1. `--enable_mock`：不加载模型的假后端，让 e2e 与 app 联调不依赖 GPU 与权重。
2. manifest 的兼容纪律：新增字段一律 Optional，并在文件里写明理由。
3. 引擎自述页：`/` 与 `/setting` 让引擎解释自己；karakara 的 `/v1` 全是 JSON，加一个
   只读门户页成本很低。
4. e2e 按端点一文件，外加 speed benchmark 目录。
5. CORS 的 `localapps` 模式，等有 web 客户端时再说。

不建议照搬：同步接口、引擎侧持久状态、两套错误形状、无版本前缀。

## 11. 复现

```bash
git clone --depth 1 --single-branch https://github.com/VOICEVOX/voicevox_engine.git references/voicevox_engine
cd references/voicevox_engine && git log -1 --format='%H %ad %s' --date=iso
# 行数
Get-ChildItem voicevox_engine -Recurse -File -Filter *.py | ForEach-Object { (Get-Content $_.FullName).Count } | Measure-Object -Sum
# 端点清单
Select-String -Path voicevox_engine/app/routers/*.py -Pattern '@router\.(get|post|put|delete)\('
```
