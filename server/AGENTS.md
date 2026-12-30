# Ferry 后端行为与回归入口

在仓库根目录运行 `.\.venv\Scripts\python.exe -B -X utf8 tests\run_backend.py`。下表记录下载和订阅行为，以及对应的实现与离线回归文件。

| 行为 | 实现 | 回归文件 |
| --- | --- | --- |
| 断线从实际落盘位置续传，收到错误范围时不追加 | `worker.fetch_segment`、`segment.parse_content_range` | `transfer_test.py` |
| HTTP 和 HLS 合并时保留已有同名文件 | `manifest.merge_path`、`manifest.publish_file` | `transfer_test.py` |
| 暂停撤销队位，恢复排到队尾，BT 也受并发数限制 | `Engine._schedule_loop`、`TorrentTask._run` | `engine_test.py` |
| 删除未完成任务时保留已有同名成品 | `Engine.remove` | `engine_test.py` |
| RSS 超额或失败项可重试，任务和已处理标记一起提交 | `Engine.check_subscription`、`SubscriptionRepo.add_item` | `rss_test.py` |
| 单文件与批量下载使用最后一次刷新的夸克会话 | `quark._TransferSession`、`quark.download_headers` | `quark_test.py` |
| 更新清单单源遇临时网关错误最多尝试三次，多源依次切换 | `updater._get_with_retry`、`updater._fetch_manifest` | `updater_retry_test.py` |
| RSS 和更新请求逐跳检查目标地址 | `feed.fetch_feed`、`updater._public_stream` | `rss_test.py` |
| 代理构建或设置写入失败时，保留原有设置和缓存 | `Engine.update_settings`、`SettingsRepo.patch` | `engine_test.py` |
