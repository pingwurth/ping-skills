"""性能 / SQL 专项扫描器正反例回归测试。"""

from __future__ import annotations

from psr.config import build_config
from psr.parser import parse_java_source
from psr.scanners.perf_scan import scan_java_perf, scan_mybatis_xml_perf, scan_sql_perf


def _scan_java(src: str, added_lines: set[int] | None = None, rel: str = "src/main/java/com/acme/OrderService.java"):
    cfg = build_config()
    masked, line_starts, types = parse_java_source(src)
    return scan_java_perf(rel, src, masked, line_starts, types, cfg, added_lines)


def test_loop_db_and_rpc_detected_and_partition_batch_exempted():
    src = """
    package com.acme;
    public class OrderService {
        private UserMapper userMapper;
        private PayFeign payClient;
        private CustomRepo repo;

        public void bad(List<Long> ids) {
            for (Long id : ids) {
                userMapper.selectById(id);
                payClient.queryStatus(id);
            }
            ids.forEach(userMapper::deleteById);
            ids.stream().map(id -> repo.findById(id)).toList();
        }

        public void goodPartition(List<Long> ids) {
            for (List<Long> chunk : Lists.partition(ids, 200)) {
                userMapper.insertBatch(chunk);
                payClient.queryBatchStatus(chunk);
            }
        }
    }
    """
    findings, _ = _scan_java(src)
    rules = [(f.rule_id, f.symbol) for f in findings]
    assert ("PERF_LOOP_DB_CALL", "userMapper.selectById") in rules
    assert ("PERF_LOOP_RPC_CALL", "payClient.queryStatus") in rules
    assert ("PERF_LOOP_DB_CALL", "userMapper.deleteById") in rules
    assert ("PERF_LOOP_DB_CALL", "repo.findById") in rules
    # 分片循环内的批量调用不应误报
    assert not any("insertBatch" in sym or "queryBatchStatus" in sym for _, sym in rules)


def test_optional_map_not_flagged_as_loop():
    src = """
    package com.acme;
    public class OrderService {
        private UserMapper userMapper;
        public String loadName(Long id) {
            return Optional.ofNullable(id).map(x -> userMapper.selectById(x)).orElse(null);
        }
    }
    """
    findings, _ = _scan_java(src)
    assert not any(f.rule_id == "PERF_LOOP_DB_CALL" for f in findings)


def test_loop_invariant_heavy_objects_detected():
    src = """
    package com.acme;
    public class ParseService {
        public void parseAll(List<String> rows) {
            for (String row : rows) {
                Pattern p = Pattern.compile("^[0-9]+$");
                ObjectMapper om = new ObjectMapper();
                SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd");
            }
        }
    }
    """
    findings, _ = _scan_java(src)
    invs = [f for f in findings if f.rule_id == "PERF_LOOP_INVARIANT"]
    assert len(invs) == 3
    assert all(f.severity == "P1" for f in invs)


def test_duplicate_call_detected_with_branch_and_mutation_isolation():
    src = """
    package com.acme;
    public class OrderService {
        private UserMapper userMapper;
        private ConfigService configService;

        public void badDuplicate(Long userId) {
            User u1 = userMapper.selectById(userId);
            String cfg = configService.getByKey("rate");
            if (u1 != null) {
                User u2 = userMapper.selectById(userId);
                String cfg2 = configService.getByKey("rate");
            }
        }

        public void goodMutuallyExclusiveBranches(boolean flag, Long userId) {
            if (flag) {
                userMapper.selectById(userId);
            } else {
                userMapper.selectById(userId);
            }
        }

        public void goodInvalidatedByWriteAndReassign(Long userId) {
            userMapper.selectById(userId);
            userMapper.updateById(userId);
            userMapper.selectById(userId);

            configService.getByKey(userId);
            userId = userId + 1;
            configService.getByKey(userId);
        }

        public void goodPojoGettersNotFlagged(OrderDTO dto) {
            Long a = dto.getUserId();
            Long b = dto.getUserId();
        }
    }
    """
    findings, _ = _scan_java(src)
    dups = [f for f in findings if f.rule_id == "PERF_DUPLICATE_CALL"]
    syms = {f.symbol for f in dups}
    assert syms == {"userMapper.selectById", "configService.getByKey"}
    assert len(dups) == 2
    assert all(f.severity == "P2" for f in dups)


def test_transactional_remote_call_and_after_commit_exemption():
    src = """
    package com.acme;
    public class TradeService {
        private NotifyFeign notifyClient;
        private RabbitTemplate rabbitTemplate;

        @Transactional(rollbackFor = Exception.class)
        public void badTx(Long orderId) {
            notifyClient.pushOrder(orderId);
            rabbitTemplate.convertAndSend("ex", "rk", orderId);
            Thread.sleep(100);
        }

        @Transactional
        public void goodAfterCommit(Long orderId) {
            TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                @Override
                public void afterCommit() {
                    notifyClient.pushOrder(orderId);
                }
            });
        }
    }
    """
    findings, hotspots = _scan_java(src)
    tx_hits = [f for f in findings if f.rule_id == "PERF_TX_REMOTE_CALL"]
    assert len(tx_hits) == 3
    assert {f.symbol for f in tx_hits} == {"notifyClient.pushOrder", "rabbitTemplate.convertAndSend", "Thread.sleep"}
    assert len(hotspots) == 2


def test_unbounded_query_and_leading_wildcard_in_java_mybatis_and_sql():
    cfg = build_config()
    java_src = """
    package com.acme;
    public class ReportService {
        private OrderMapper orderMapper;
        public List<Order> bad() {
            orderMapper.selectList(null);
            orderMapper.findAll();
            return orderMapper.selectList(new LambdaQueryWrapper<>());
        }
    }
    """
    jf, _ = _scan_java(java_src)
    assert sum(1 for f in jf if f.rule_id == "PERF_UNBOUNDED_QUERY") == 3

    xml_src = """<?xml version="1.0" encoding="UTF-8"?>
    <mapper namespace="com.acme.OrderMapper">
        <select id="listAllOrders" resultType="Order">
            SELECT id, user_id FROM t_order WHERE name LIKE '%vip%'
        </select>
        <select id="selectPageOrders" resultType="Order">
            SELECT id FROM t_order WHERE status = #{status}
        </select>
        <select id="countOrders" resultType="long">
            SELECT COUNT(1) FROM t_order
        </select>
        <select id="getOrder" resultType="Order">
            SELECT id FROM t_order WHERE id = #{id}
        </select>
        <select id="listLimited" resultType="Order">
            SELECT id FROM t_order LIMIT 50
        </select>
    </mapper>
    """
    xf = scan_mybatis_xml_perf("mapper/OrderMapper.xml", xml_src, cfg, None)
    assert [(f.rule_id, f.symbol) for f in xf] == [
        ("PERF_LEADING_WILDCARD_LIKE", "listAllOrders"),
        ("PERF_UNBOUNDED_QUERY", "listAllOrders"),
    ]

    sql_src = "-- SELECT * FROM t WHERE x LIKE '%ignored%'\nSELECT id FROM t WHERE title LIKE '%abc';\n"
    sf = scan_sql_perf("db/query.sql", sql_src, cfg, None)
    assert len(sf) == 1
    assert sf[0].rule_id == "PERF_LEADING_WILDCARD_LIKE"
    assert sf[0].line == 2
