# 积分导出异步执行走 Redis Stream

积分记录导出可达几十万行、分钟级耗时，必须异步执行。member-server 已引入 redis mq starter（消费组、手动 ack、pending 超 5 分钟自动重投、@EnableScheduling 均已就绪），因此新增一个 AbstractRedisStreamMessageListener 消费导出消息即可，零新增依赖与中间件；备选 XXL-Job 轮询需给 member 引入 starter-job 并配置调度中心，@Async 内存队列在实例重启时丢任务，均弃。任务领取用状态 CAS（仅 PENDING 可领取）保证重投幂等。日后有人想改用 XXL-Job 或线程池执行导出，先看这里。
