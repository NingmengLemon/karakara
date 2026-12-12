"""karakara-engine：把 core 的对齐能力暴露成无状态 HTTP job API。

engine 不持有工程、音频库或长期歌词状态；每个 job 自带输入，结束后只在短 TTL 内
保留临时产物。app 负责工程与缓存，失败或重启后重新提交 job 即可。

设计依据见 ``docs/design/2026-12-08-engine-app-refactor.md`` §6。
"""

__version__ = "0.1.0"
