"""变更风险专项扫描器正反例回归测试（DDL 破坏/锁表/无 WHERE + 对外 API 破坏性变更）。"""

from __future__ import annotations

from psr.config import build_config
from psr.scanners.change_scan import (
    scan_java_breaking_api,
    scan_mybatis_xml_change_risks,
    scan_sql_change_risks,
)


def test_sql_destructive_and_lock_risks():
    cfg = build_config()
    sql = """
-- DROP TABLE commented_safe;
DROP TABLE t_legacy;
TRUNCATE TABLE t_audit;
DELETE FROM t_temp;
UPDATE t_user SET status = 0;
ALTER TABLE t_order ADD COLUMN tenant_id BIGINT NOT NULL;
ALTER TABLE t_order ADD COLUMN remark VARCHAR(64) DEFAULT '';
ALTER TABLE t_order ADD COLUMN safe_col INT DEFAULT 0, ALGORITHM=INSTANT, LOCK=NONE;
CREATE INDEX idx_order_user ON t_order(user_id);
CREATE INDEX CONCURRENTLY idx_safe ON t_order(status);
"""
    findings, hotspots = scan_sql_change_risks("sql/V20261212__migrate.sql", sql, cfg, None)
    destr = [f for f in findings if f.rule_id == "CHG_DDL_DESTRUCTIVE"]
    assert len(destr) == 4
    assert all(f.severity == "P0" for f in destr)

    locks = [f for f in findings if f.rule_id == "CHG_DDL_LOCK_RISK"]
    by_sym = {f.symbol: f for f in locks}
    assert by_sym["t_order.tenant_id"].severity == "P1"  # NOT NULL 无 DEFAULT -> P1 阻断
    assert by_sym["ALTER t_order"].severity == "P2"      # 缺 ALGORITHM/LOCK -> P2 启发式
    assert by_sym["INDEX idx_order_user"].severity == "P2"
    assert "INDEX idx_safe" not in by_sym
    assert len(hotspots) >= 2


def test_create_table_on_update_timestamp_not_flagged_as_update_without_where():
    cfg = build_config()
    ddl = """
    CREATE TABLE IF NOT EXISTS `t_order` (
        `id` bigint NOT NULL AUTO_INCREMENT,
        `update_time` datetime DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (`id`)
    ) ENGINE=InnoDB DEFAULT CHARACTER SET=utf8mb4;
    """
    findings, _ = scan_sql_change_risks("sql/init.sql", ddl, cfg, None)
    assert findings == []


def test_mybatis_update_delete_without_where():
    cfg = build_config()
    xml = """<?xml version="1.0" encoding="UTF-8"?>
    <mapper namespace="com.acme.OrderMapper">
        <delete id="wipeAll">
            DELETE FROM t_order
        </delete>
        <update id="resetAll">
            UPDATE t_order SET status = 0
        </update>
        <update id="safeDynamic">
            UPDATE t_order SET status = #{status}
            <where>id = #{id}</where>
        </update>
    </mapper>
    """
    findings = scan_mybatis_xml_change_risks("mapper/OrderMapper.xml", xml, cfg, None)
    assert [f.symbol for f in findings] == ["wipeAll", "resetAll"]
    assert all(f.severity == "P0" for f in findings)


def test_breaking_api_controller_feign_dto_and_additive_exemption():
    cfg = build_config()

    old_ctrl = """
    @RestController
    @RequestMapping("/api/v1/orders")
    public class OrderController {
        @GetMapping("/list")
        public List<OrderRespVO> list(@RequestParam Long userId) { return null; }

        @PostMapping("/cancel")
        public void cancel(@RequestParam Long id) {}
    }
    """
    new_ctrl = """
    @RestController
    @RequestMapping("/api/v1/orders")
    public class OrderController {
        @GetMapping("/list")
        public List<OrderRespVO> list(@RequestParam Long userId,
                                      @RequestParam(required = false) Integer page,
                                      @RequestParam String mandatoryExtra) { return null; }

        @DeleteMapping("/cancel")
        public void cancel(@RequestParam Long id) {}

        @GetMapping("/new-endpoint")
        public String added() { return "ok"; }
    }
    """
    f_ctrl = scan_java_breaking_api("src/main/java/com/acme/OrderController.java", old_ctrl, new_ctrl, cfg)
    syms = {f.symbol for f in f_ctrl}
    assert "POST /api/v1/orders/cancel" in syms           # POST 改为 DELETE -> 破坏
    assert "GET /api/v1/orders/list:mandatoryExtra" in syms  # 新增必填参数 -> 破坏
    assert not any("page" in s or "new-endpoint" in s for s in syms)  # 可选参数/新端点不误报

    old_api = """
    @FeignClient(name = "pay-service")
    public interface PayApi {
        PayResp query(Long orderId);
        void refund(Long orderId, BigDecimal amount);
    }
    """
    new_api = """
    @FeignClient(name = "pay-service")
    public interface PayApi {
        String query(Long orderId);
        void refund(String orderId, BigDecimal amount);
        void newPing();
    }
    """
    f_api = scan_java_breaking_api("src/main/java/com/acme/PayApi.java", old_api, new_api, cfg)
    assert {f.symbol for f in f_api} == {"PayApi.query", "PayApi.refund"}

    old_dto = """
    public class OrderRespVO {
        private static final long serialVersionUID = 1L;
        private Long id;
        private String orderNo;
        @JsonProperty("total_amt")
        private BigDecimal totalAmount;
    }
    """
    new_dto = """
    public class OrderRespVO {
        private static final long serialVersionUID = 1L;
        private String id;
        @JsonProperty("total_amt")
        private BigDecimal amountRenamedFieldStillSameWire;
        private String extraNewField;
    }
    """
    f_dto = scan_java_breaking_api("src/main/java/com/acme/OrderRespVO.java", old_dto, new_dto, cfg)
    assert {f.symbol for f in f_dto} == {"OrderRespVO.id", "OrderRespVO.orderNo"}

    # 整文件删除对外 API
    f_del = scan_java_breaking_api("src/main/java/com/acme/PayApi.java", old_api, None, cfg)
    assert len(f_del) == 1
    assert f_del[0].evidence == "change=FILE_DELETED"
