# 导出文件经新增 octet-stream RPC 流式上传 infra

导出文件为单文件、可达几十 MB，而既有 FileApi.createFile 是 JSON + base64 的 byte[] 契约（体积膨胀约 33%，整文件驻留两端内存，Feign 默认超时易被大报文拖垮），分卷多文件又会破坏"一个任务一个 Excel"的产品语义。故刻意偏离既有 createFile 惯例：给 FileApi 新增 octet-stream 上传 RPC（name/directory/type 走 query 参数，body 为原始字节流），infra 侧委托已有 FileService.createFile(InputStream, size, ...) 流式落存储。这不是失误，不要"修回"base64 JSON 通道；日后新增大文件上传场景可复用此 RPC。
