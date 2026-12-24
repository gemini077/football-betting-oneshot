# 竞彩日历摘要的私有传输试验

试验接续[日历来源核对](jc-calendar-source-review-20261224.md)，只传输一份已指定哈希的摘要。不会建立存储桶、配置密钥、启动定时服务、改写赛程或触发预测。生产条件仍要求两个来源独立佐证。若销售页没有日期表头，传输成功也不能确认空档。

## 验证范围

[自动检查](../../.github/workflows/jc-calendar-transfer-check.yml)随相关 PR 运行。两个独立 GitHub 托管任务只通过任务输出交接合成样例，存储请求在客户端边界模拟。固定的全零响应哈希标记测试样例。任务无需存储密钥，不会把真实日历放入公开日志、缓存或产物。该检查仅覆盖自动交接及接收端校验，无法证明私有存储的实际权限、跨网络可达性或连续运行能力。

[传输命令](../../scripts/jc_calendar_transfer.py)复用已有 boto3 客户端和 SnapshotStore。每次限定一个对象，键为 `jc-calendar/shadow/v1/<digest>.json`，不列目录、不查找最新文件。上传要求服务支持[条件写入](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)，同名对象已存在时返回失败。接收限制为 2,048 字节，校验长度、规范化 JSON、指定摘要、来源、接收时刻、销售日和有效期。下载后仍须用独立销售页复核。到达 30 分钟或上海 11 点换日即失效。

## 隔离与运行

仅在已授权的私有测试环境运行以下命令。两端从受信配置读取 `JC_SHADOW_ENDPOINT_URL`、`JC_SHADOW_BUCKET`、`JC_SHADOW_REGION`，端点只接受 HTTPS。单独配置两端身份，不读取历史赛果库的环境变量。发布侧使用 `JC_SHADOW_PUBLISH_ACCESS_KEY_ID` 和 `JC_SHADOW_PUBLISH_SECRET_ACCESS_KEY`，仅允许条件写入该前缀。读取侧使用 `JC_SHADOW_RECEIVE_ACCESS_KEY_ID` 和 `JC_SHADOW_RECEIVE_SECRET_ACCESS_KEY`，仅允许读取该前缀。两端均无需删除权限。

发布机以本次 capture 成功返回的 digest 为参数。采集失败时结束本轮，不转用前一份摘要。

```powershell
$receipt = python scripts/jc_calendar_shadow.py capture | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or $receipt.status -ne 'CAPTURED') { throw '本次没有可用日历' }
python scripts/jc_calendar_transfer.py publish --digest $receipt.digest
if ($LASTEXITCODE -ne 0) { throw '发布尚未确认' }
```

接收机由独立可信的任务控制通道指定本轮 expectedDigest。内容哈希没有发送者身份信息，不能由接收端自行从桶名、文件名或公开 PR 推断。控制通道应绑定本轮任务并防止重新提交旧指令。当前命令未实现控制通道，仍在有效期内的相同摘要可以再次按指定哈希读取。

```powershell
python scripts/jc_calendar_transfer.py receive --digest $expectedDigest
if ($LASTEXITCODE -ne 0) { throw '接收失败，停止复核' }
python scripts/jc_calendar_shadow.py compare --digest $expectedDigest
if ($LASTEXITCODE -ne 0) { throw '无法确认两个来源一致' }
```

断线后可在剩余有效期内重新读取同一摘要。若上传确认丢失，重复写入返回 ALREADY_EXISTS 不能作为成功凭据，须由可信读取方核对指定对象。正式评估前仍需独立验证匿名拒绝、发布与读取身份隔离、实际传输、来源许可和持续调度。
