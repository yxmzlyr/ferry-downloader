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
| 损坏的设置逐项回退，无法恢复的任务保留在库中，RSS 去重记录异常时只建基线 | `SettingsRepo._load`、`SubscriptionRepo._decode`、`Engine.start` | `stability_test.py` |
| 代理和证书配置异常时允许本地修复，共享 HTTP 客户端拒绝发送请求 | `Engine.start`、`Engine.update_settings` | `stability_test.py` |
| 新安装选择可写盘，保留找到的数据库和用户指定路径，启动失败释放资源 | `config._data_root`、`SettingsRepo.prepare_download_dir`、`lifespan` | `stability_test.py` |
| 端口冲突、系统代理或缓存目录异常不干扰本机启动探针 | `desktop.free_port`、`desktop.wait_ready`、`desktop._prepare_webview_cache` | `window_api_test.py` |
| 单任务异常不阻断调度、进度采样和快照，切换代理时延后关闭在用连接池 | `Engine._schedule_loop`、`Engine._tick_loop`、`Engine._replace_client` | `engine_test.py` |
| 断点清单必须连续且完整，旧分片无法清理时不得复用，磁盘满时停止网络重试 | `Manifest.from_dict`、`manifest.reset_workspace`、`worker.fetch_segment` | `transfer_test.py` |

真实 HTTP 服务及重启续传使用 `tests/run_e2e.py`。测试源和应用只绑定临时回环端口，服务退出后再清理临时数据库和下载文件。
