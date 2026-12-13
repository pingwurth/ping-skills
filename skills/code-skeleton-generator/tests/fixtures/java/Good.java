package com.demo.service.impl;

import java.util.List;

import jakarta.validation.constraints.Max;
import org.springframework.stereotype.Service;

import com.demo.service.DeptCreateReqVO;
import com.demo.service.DeptManager;
import com.demo.service.DeptService;

/**
 * 部门服务实现。
 */
@Service
public class DeptServiceImpl implements DeptService {

    /** 部门管理器。 */
    private final DeptManager deptManager;

    /** 自身代理（事务自调用）。 */
    private DeptServiceImpl self;

    /** 分页大小上限。 */
    @Max(10)
    private int pageSize;

    public DeptServiceImpl(DeptManager deptManager) {
        this.deptManager = deptManager;
    }

    /**
     * 创建部门。
     *
     * @param req 部门信息
     * @return 部门 id
     */
    @Override
    public Long createDept(DeptCreateReqVO req) {
        // TODO 校验名称唯一 → 转 DO → 落库 → 返回 id
        throw new UnsupportedOperationException("TODO: createDept");
    }

    /**
     * 删除部门。
     *
     * @param id 部门 id
     */
    @Override
    public void deleteDept(Long id) {
        // TODO 校验存在 → 删除 → 发事件
        throw new UnsupportedOperationException("TODO: deleteDept");
    }

    /**
     * 查询部门列表。
     *
     * @return 部门列表
     */
    @Override
    public List<DeptCreateReqVO> listDepts() {
        // TODO 查库 → 转 VO
        throw new UnsupportedOperationException("TODO: listDepts");
    }
}
