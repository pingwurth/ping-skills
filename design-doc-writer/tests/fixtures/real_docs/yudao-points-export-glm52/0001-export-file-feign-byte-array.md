# 导出文件经 FileApi byte[] 上传而非扩展流式接口

会员积分明细异步导出的单文件可达几十 MB（50 万行 xlsx 约 20-60MB）。infra 文件服务的 RPC 契约 `FileApi.createFile(byte[])` 只接受 byte[]（Feign 走 JSON base64），本可以扩展流式/multipart 上传接口，但那要改动被全部模块共用的公共 RPC 契约与 Feign 编码器。决定：member-server 先流式写本地临时文件，读回 byte[] 经现有 FileApi 上传后删临时文件——内网服务间直连（不经网关）、任务低频（日均个位数到两位数）、文件几十 MB 量级，瞬时内存与耗时可接受。日后单文件到百 MB 量级或任务频次显著上升时，再为 FileApi 增加流式上传接口替换此链路。
