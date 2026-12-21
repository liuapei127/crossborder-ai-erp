from __future__ import annotations

"""
公共演示数据初始化脚本（严格对齐资料包 09：模拟业务数据与演示场景包）。
命令行仅初始化空演示库。已有记录时拒绝覆盖。
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.core.config import BASE_DIR, settings
from app.core.db_access import MYSQL_DEMO
from app.core.database import Base, SessionLocal, init_db
from app.core.security import ACTIONS, MODULES
from app.models.entities import (
    AdAutomationRule,
    AdCampaign,
    AdCreativeAsset,
    AdDailyFact,
    AdDaypartingPolicy,
    AdKeywordFact,
    AuditLog,
    CustomerTicket,
    ExchangeRateVersion,
    FbaShipmentPlan,
    FbaShipmentPlanItem,
    FinancialTransaction,
    FreightBill,
    HandoffTodo,
    InventoryBalance,
    InventoryTransaction,
    Listing,
    OffsiteAdRecord,
    PaymentRequest,
    Platform,
    Product,
    ProductReview,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Refund,
    ReturnOrder,
    RolePermission,
    SKU,
    SalesOrder,
    SalesOrderItem,
    SettlementBatch,
    Shipment,
    Store,
    Supplier,
    SupplierQuote,
    User,
    Warehouse,
)


US, UK = "store-amz-us", "store-amz-uk"
SZ, FBA_US, FBA_UK = "wh-sz-cn", "wh-fba-us", "wh-fba-uk"
DEMO_BARCODES = {
    "sku-a100": "EAN-6900001001001",
    "sku-a200": "EAN-6900001002002",
    "sku-a300": "EAN-6900001003003",
    "sku-a400": "EAN-6900001004004",
    "sku-a500": "EAN-6900001005005",
}


def _seed_employees(db: Session):
    both = f"{US},{UK}"
    local_us = f"{SZ},{FBA_US}"
    all_warehouses = f"{local_us},{FBA_UK}"
    employees = [
        ("u-admin", "admin", "陈总控 · 系统管理员", "系统管理员", "admin", "dashboard", "*", "*",
         ",".join(MODULES), ",".join(ACTIONS), "维护岗位授权，复核 AI 操作审计。"),
        ("u-boss", "boss", "周明远 · 老板/审批人", "老板/审批人", "approver", "dashboard", "*", "*",
         "dashboard,catalog,procurement,sales,inventory,logistics,ads,finance,rma,ai_workbench", "final,download", "核查全业务经营与库存异常，终审业务申请，由财务登记付款。"),
        ("u-us-ops", "us_ops", "张薇 · 店铺运营(美区)", "店铺运营", "operator", "sales", US, local_us,
         "dashboard,catalog,sales,inventory,ads,rma", "ops,listing,download", "核查异常订单与美区库存，跟进美国站评论和 Listing。"),
        ("u-us-ads", "us_ads", "林晓 · 广告专员(美区)", "广告专员", "ads_specialist", "ads", US, local_us,
         "ads,catalog,inventory,dashboard", "ads,download", "结合库存检查 ACOS，提交否词和预算调整草稿。"),
        ("u-cs-amy", "cs_amy", "赵敏 · 销售与客服专员", "销售与客服", "sales_cs", "rma", both, all_warehouses,
         "rma,sales", "ops", "核对订单与退货证据，再交接仓库质检。"),
        ("u-buyer", "buyer_li", "李浩 · 采购与供应链", "采购与供应链", "buyer", "procurement", "*", all_warehouses,
         "catalog,procurement,inventory,logistics", "purchase,download", "检查缺货预警与头程在途，核价并提交采购单，跟进次品。"),
        ("u-warehouse", "wh_wang", "王强 · 仓库与质检主管", "仓库与质检", "warehouse", "inventory", "*", SZ,
         "inventory,logistics", "stock,download", "清点深圳仓实收，区分良品、次品和待检品。"),
        ("u-finance", "fin_wu", "吴静 · 财务专员", "财务专员", "finance", "finance", "*", "*",
         "dashboard,procurement,sales,finance,logistics,rma,ads", "refund,download", "分币种核对销售采购、结算差异，核实退货后审批退款。"),
        ("u-pm", "pm_chen", "林致远 · 产品经理(PM)", "产品经理(PM)", "pm", "catalog", "*", all_warehouses,
         "dashboard,catalog,sales,ads,inventory,rma,ai_workbench", "listing,coordinate,download",
         "负责单品全生命周期资料、Listing 与利润归因，发起并复核结案跨部门整改联动。"),
    ]
    for uid, username, display, job, role, home, stores, warehouses, modules, actions, hint in employees:
        db.add(RolePermission(role=role, title=job, home_module=home, allowed_modules=modules,
                              allowed_actions=actions, sop_hint=hint))
        user = db.get(User, uid)
        if not user:
            user = User(id=uid, role=role, allowed_store_ids=stores, allowed_warehouse_ids=warehouses)
            db.add(user)
        user.username, user.display_name, user.job_title, user.home_module = username, display, job, home


def _seed_todos(db: Session, now: datetime):
    # 接收岗位、上游岗位、模块、页签、业务编号、事项、店铺、仓库
    rows = [
        ("admin", "system", "system", None, "RBAC-001", "系统授权及 AI 治理待复核", None, None),
        ("approver", "ads_specialist", "dashboard", None, "EX-001", "A100 断货+烧钱止损建议终审", US, None),
        ("approver", "finance", "finance", None, "SET-US-202612-W1", "美国站结算单迟到 18h 督办", US, None),
        ("operator", "sales_cs", "sales", None, "SO-US-88431", "异常订单冻结核实", US, None),
        ("operator", "sales_cs", "catalog", None, "REV-US-103", "A100 尺寸差评核查 Listing", US, None),
        ("ads_specialist", "operator", "ads", "keywords", "A100", "高 ACOS (63.6%) 零转化烧钱词止损待处理", US, None),
        ("sales_cs", "system", "rma", None, "TKT-US-1001", "买家退货咨询工单", US, None),
        ("sales_cs", "warehouse", "rma", None, "TKT-US-1002", "无单包裹待取证", US, None),
        ("sales_cs", "system", "rma", None, "TKT-UK-2001", "英国站售后工单", UK, None),
        ("buyer", "system", "procurement", None, "SKU-A100", "FBA 断货高危（3.6天 < 14天交期）待补货", US, FBA_US),
        ("buyer", "system", "procurement", None, "SKU-A400", "英国站缺货预警（3.0天 < 20天交期）待补货", UK, FBA_UK),
        ("warehouse", "sales_cs", "inventory", None, "RMA-20261211-005", "国内仓退货包裹待清点质检", US, SZ),
        ("warehouse", "sales_cs", "inventory", None, "RMA-20261211-006", "待检品复检转良任务", US, SZ),
        ("finance", "warehouse", "logistics", None, "FRT-US-1206", "美线头程账单含查验费 USD 3.50 待审批", US, None),
        ("finance", "warehouse", "logistics", None, "FRT-UK-1201", "英线头程账单 GBP 186.00 待入账", UK, None),
        ("finance", "ads_specialist", "ads", "billing", "AD-SET-US-01", "广告账单与结算扣款差异 USD 5.50 待对账", US, None),
        ("finance", "system", "finance", None, "SET-US-202612-W1", "美国站周结算单迟到 18h 待核对", US, None),
        ("pm", "sales_cs", "ai_workbench", "agents", "COORD-A100", "A100 尺寸退货跨部门整改单待跟进验收", US, None),
    ]
    for i, (role, source, module, tab, ref, title, store, warehouse) in enumerate(rows, 1):
        db.add(HandoffTodo(id=f"todo-seed-{i:02d}", target_role=role, source_role=source, target_module=module,
                           target_tab=tab, ref_type=ref.split("-")[0], ref_id=ref, title=f"{ref} {title}",
                           store_id=store, warehouse_id=warehouse, created_at=now - timedelta(minutes=i)))


def _seed_catalog_and_transfer(db: Session, now: datetime):
    materials = {"sku-a100": "钢", "sku-a200": "硅胶", "sku-a300": "尼龙",
                 "sku-a400": "防水尼龙", "sku-a500": "硅胶"}
    for sku in db.scalars(select(SKU).where(SKU.id.in_(materials.keys()))):
        sku.us_compliance, sku.uk_compliance, sku.eu_compliance = "FCC/CPSC 已核验", "UKCA 已核验", "CE/RoHS 待补齐"
        sku.specs_json = json.dumps({"box_cm": [32, 18, 8], "weight_g": 420,
                                     "material": materials[sku.id]}, ensure_ascii=False)
        supplier = db.get(Supplier, sku.default_supplier_id) if sku.default_supplier_id else None
        if supplier:
            db.add(SupplierQuote(id=f"quote-{sku.id}", sku_id=sku.id, supplier_id=supplier.id,
                                 version_no=1, unit_cost=sku.unit_cost, currency=sku.currency,
                                 moq=sku.moq, lead_time_days=supplier.lead_time_days,
                                 is_selected=True, note="期初选用报价", created_by="u-buyer", created_at=now))
    db.add(Listing(id="lst-300-uk", store_id=UK, sku_id="sku-a300", asin="B0DEMO3002", msku="UK-A300-5M",
                   title="Reflective Retractable Dog Lead 5m", bullet_points="One-button brake; Reflective stitching",
                   keywords="dog lead, retractable, reflective", updated_at=now))
    db.add(FbaShipmentPlan(
        id="plan-sz-1211", plan_no="TRF-SZ-1211", from_warehouse_id=SZ, to_warehouse_id=FBA_US, store_id=US,
        carrier="Matson-Sea-Demo", channel_code="SEA-US", planned_eta=date(2026, 12, 26),
        status="draft", created_by="u-buyer", created_at=now, note="草稿尚未锁定库存",
        items=[FbaShipmentPlanItem(id="plan-item-1211", sku_id="sku-a100", planned_qty=2)],
    ))


def _seed_ads(db: Session, now: datetime):
    db.add_all([
        AdCampaign(id="cmp-sb-100", store_id=US, sku_id="sku-a100", ad_type="SB",
                   campaign_name="SB-US-DeskShelf-Video", daily_budget=35, currency="USD"),
        AdCampaign(id="cmp-sd-300", store_id=US, sku_id="sku-a300", ad_type="SD",
                   campaign_name="SD-US-Pet-Retarget", daily_budget=20, currency="USD"),
    ])
    for i, (sku, term, match, bid, clicks, spend, orders, sales) in enumerate([
        ("a100", "metal bathroom shelf", "search_term", "3.00", 28, "84.00", 0, "0"),
        ("a100", "kitchen spice rack metal", "search_term", "3.10", 22, "68.00", 0, "0"),
        ("a100", "bamboo desk riser", "broad", "1.60", 6, "9.60", 0, "0"),
        ("a300", "reflective dog leash", "exact", "0.75", 35, "22.40", 8, "135.92"),
        ("a300", "retractable dog leash", "phrase", "0.85", 28, "19.60", 6, "101.94"),
    ], 1):
        db.add(AdKeywordFact(id=f"kw-{i}", campaign_id=f"cmp-{sku}", store_id=US, sku_id=f"sku-{sku}",
                             term_type="search_term" if match == "search_term" else "keyword", keyword_text=term,
                             match_type=match, bid=Decimal(bid), clicks=clicks, spend=Decimal(spend),
                             orders=orders, attributed_sales=Decimal(sales), currency="USD"))
    schedule = [0.6 if h < 6 else 1.2 if 19 <= h < 23 else 1 for h in range(24)]
    db.add(AdDaypartingPolicy(id="policy-us", name="北美工作日高峰策略", marketplace="US",
                              timezone="America/Los_Angeles", schedule_json=json.dumps(schedule),
                              est_weekly_saving=Decimal("23.80"), currency="USD"))
    for code, name, condition, action, params in [
        ("STOP-LOSS", "高耗零转化止损", "7 天花费 ≥ USD 30、零订单、点击 ≥ 10", "negative_keyword",
         {"min_spend": 30, "currency": "USD", "orders": 0, "min_clicks": 10}),
        ("LOW-STOCK", "低库存防断货控预算", "ACOS > 45% 且可售 < 7 天", "decrease_budget",
         {"acos_gt": 45, "cover_lt": 7, "percent": 30}),
        ("SCALE-UP", "高投产放量", "ACOS < 25%、预算利用率 ≥ 90%、可售 ≥ 14 天", "increase_budget",
         {"acos_lt": 25, "utilization_gte": 90, "cover_gte": 14, "percent": 20}),
        ("SMALL-SAMPLE", "小样本保护", "点击 < 10 时跳过降价和否词", "skip", {"clicks_lt": 10}),
    ]:
        db.add(AdAutomationRule(id=f"rule-{code.lower()}", rule_code=f"RULE-{code}", name=name,
                                condition_text=condition, action_type=action, params_json=json.dumps(params), enabled=True))
    for i, (sku, kind, title, views, ctr, cvr, state) in enumerate([
        ("a100", "SB", "桌面收纳组装视频", 12500, "1.82", "3.20", "approved"),
        ("a300", "SD", "反光牵引绳夜跑场景", 9800, "2.10", "8.50", "approved"),
        ("a100", "SP", "金属架尺寸说明图", 0, "0", "0", "pending"),
    ], 1):
        db.add(AdCreativeAsset(id=f"asset-{i}", asset_code=f"ASSET-US-00{i}", store_id=US, sku_id=f"sku-{sku}",
                               ad_type=kind, title=title, version_label="v1.0", impressions=views,
                               ctr_pct=Decimal(ctr), cvr_pct=Decimal(cvr), review_status=state, created_at=now))
    for i, (sku, channel, campaign, sample, spend, clicks, sales) in enumerate([
        ("a100", "TikTok Shop", "Desk Makeover", "sent", 120, 260, "419.86"),
        ("a300", "Meta", "Pet Walk", "not_required", 60, 132, "288.83"),
        ("a300", "KOL", "DemoPaws", "delivered", 85, 155, "305.82"),
    ], 1):
        db.add(OffsiteAdRecord(id=f"off-{i}", record_code=f"OFF-US-00{i}", store_id=US, sku_id=f"sku-{sku}",
                               channel=channel, campaign_or_creator=campaign, sample_status=sample,
                               attribution_code=f"DEMO{i}", spend=spend, clicks=clicks,
                               attributed_sales=Decimal(sales), currency="USD", created_at=now))


def _seed_finance_and_service(db: Session, now: datetime):
    db.add_all([
        FreightBill(id="frt-us", bill_no="FRT-US-1206", store_id=US, marketplace="US",
                    shipment_ref="FBA-INB-20261204", sku_code="SKU-A100", qty=20, carrier="Matson-Sea-Demo",
                    channel_code="SEA-US", currency="USD", base_amount=82, inspection_fee=Decimal("3.50"),
                    total_amount=Decimal("85.50"), quote_amount=82, status="pending_approval",
                    note="查验费待审批", created_at=now),
        FreightBill(id="frt-uk", bill_no="FRT-UK-1201", store_id=UK, marketplace="UK",
                    shipment_ref="FBA-INB-20261201", sku_code="SKU-A400", qty=60, carrier="DHL-Air-Demo",
                    channel_code="AIR-UK", currency="GBP", base_amount=186, inspection_fee=0,
                    total_amount=186, quote_amount=186, status="approved_pending_book", created_at=now),
        SettlementBatch(id="set-us", batch_no="SET-US-202612-W1", batch_type="platform_settlement",
                        store_id=US, currency="USD", period_label="2026-12 W1", expected_amount=8600,
                        settled_amount=Decimal("8594.50"), diff_amount=Decimal("5.50"), delay_hours=18,
                        diff_reason="结算单迟到，等待平台核对", status="delayed_pending", updated_at=now),
        SettlementBatch(id="ad-set-us", batch_no="AD-SET-US-01", batch_type="ad_billing", store_id=US,
                        currency="USD", period_label="2026-12 W1", expected_amount=520,
                        settled_amount=Decimal("514.50"), diff_amount=Decimal("5.50"),
                        diff_reason="归因跨期与未结算暂估差异", status="diff_pending", updated_at=now),
        PaymentRequest(id="AP-PO-008", req_no="REQ-AP-001", po_id="po-2026-002", supplier_id="sup-gz-pet",
                       amount=306, currency="USD", status="pending_approval", requested_by="u-finance",
                       note="AP-PO-008 已收货 60 件，请款待终审", created_at=now),
        CustomerTicket(id="ticket-us-1", ticket_no="TKT-US-1001", store_id=US, order_id="so-0006",
                       sku_code="SKU-A100", subject="退货咨询", customer_message="尺寸不合适，如何退回？",
                       ai_reply_draft="请确认商品数量和包装情况，我们会核对退货申请。", created_at=now),
        CustomerTicket(id="ticket-us-2", ticket_no="TKT-US-1002", store_id=US, order_id=None,
                       subject="无单包裹", customer_message="已寄回，未找到订单。",
                       ai_reply_draft="请补充物流单号和订单截图。", status="evidence_pending", created_at=now),
        CustomerTicket(id="ticket-uk-1", ticket_no="TKT-UK-2001", store_id=UK, order_id="so-0004",
                       sku_code="SKU-A400", subject="收纳袋拉链问题", customer_message="拉链卡住，能换货吗？",
                       ai_reply_draft="请提供故障照片，我们将核对换货条件。", created_at=now),
        ProductReview(id="review-us", review_no="REV-US-103", store_id=US, sku_id="sku-a100",
                      rating=2, topic="size_mismatch", content="尺寸图与实物不符，放不进书桌。", created_at=now),
        ProductReview(id="review-uk", review_no="REV-UK-204", store_id=UK, sku_id="sku-a400",
                      rating=3, topic="quality_defect", content="拉链不够顺畅。", created_at=now),
        ReturnOrder(id="ret-sz-005", return_no="RMA-20261211-005", order_id="so-0006", store_id=US,
                    sku_id="sku-a100", warehouse_id=SZ, requested_qty=1, customer_comment="包裹待清点",
                    status="authorized", authorized_by="u-cs-amy", requested_at=now),
        # 国内仓期初两件待检已包含此件，不额外过账。
        ReturnOrder(id="ret-sz-006", return_no="RMA-20261211-006", order_id="so-0011", store_id=US,
                    sku_id="sku-a100", warehouse_id=SZ, requested_qty=1, received_qty=1, hold_qty=1,
                    customer_comment="外箱破损，待复检", status="received", authorized_by="u-cs-amy",
                    qc_by="u-warehouse", requested_at=now),
    ])
    for base, quote, rate, day in [("USD", "CNY", "7.15", 1), ("GBP", "USD", "1.26", 1),
                                   ("USD", "CNY", "7.20", 15)]:
        version = f"FX-{base}-{quote}-202612{day:02d}"
        db.add(ExchangeRateVersion(id=version.lower(), version_no=version, base_currency=base,
                                   quote_currency=quote, rate=Decimal(rate), effective_from=date(2026, 12, day),
                                   status="scheduled" if day == 15 else "active", created_by="u-finance", created_at=now))
    so_verify = db.get(SalesOrder, "so-0066")
    if so_verify:
        so_verify.order_no = "SO-US-88431"
        so_verify.review_status = "pending_verify"
        so_verify.frozen_reason = "收货地址高频异常，待美区运营核实"


def _seed_extensions(db: Session):
    now = datetime(2026, 12, 11, 9, tzinfo=timezone.utc)
    _seed_todos(db, now)
    _seed_catalog_and_transfer(db, now)
    _seed_ads(db, now)
    _seed_finance_and_service(db, now)


def _seed_workspace(db):
    from app.domains.system.coordination import seed_coordination
    from app.domains.system.goals import seed_goals
    from app.models.entities import CompetitorSnapshot, TrackingNode

    seed_goals(db)
    seed_coordination(db)
    if db.get(Listing, "lst-100-us") and not db.get(CompetitorSnapshot, "COMP-US-100"):
        db.add(CompetitorSnapshot(
            id="COMP-US-100", sku_id="sku-a100", store_id=US, asin="B0COMP100US", currency="USD",
            price=Decimal("31.99"), rating="4.5 ★ (312 评)", specs="碳钢喷塑 · 48×24×32 cm（竞品页面标注）",
            source="Amazon US 公开商品页授权采集（演示）", captured_at=date(2026, 12, 10),
            author="美区运营 · 演示", author_id="u-us-ops", request_key="seed-comp-100", fingerprint="seed",
            created_at=datetime(2026, 12, 10, tzinfo=timezone.utc)))
    for key, stage, detail, exc in (
        ("400", "查验延误", "目的港清关查验，等待放行预约派送（演示）", "目的港清关查验"),
        ("100", "干线起运", "华东口岸干线已起运，承运商回传提单（演示）", "无异常"),
    ):
        shipment = db.get(Shipment, "shp-fba-" + key)
        if shipment and not db.scalar(select(TrackingNode.id).where(TrackingNode.shipment_id == shipment.id)):
            db.add(TrackingNode(
                id="ND-" + key, sequence=1, shipment_id=shipment.id, stage=stage, detail=detail,
                eta=shipment.estimated_eta, exception=exc, owner="物流专员", author="物流专员 · 演示",
                author_id="u-admin", request_key="seed-node-" + key, fingerprint="seed",
                created_at=datetime(2026, 12, 10, 8, tzinfo=timezone.utc)))


def upgrade_demo(db: Session):
    """create_all 不会向旧表加列。仅对已有演示库补列，保留交易、库存及已有授权。"""
    connection = db.connection()
    inspector = inspect(connection)
    for model in (User, SKU, Listing, SalesOrder, AdCampaign, ReturnOrder, Refund, InventoryTransaction):
        table = model.__table__
        existing = {c["name"] for c in inspector.get_columns(table.name)}
        additions = [c for c in table.columns if c.name not in existing]
        defaults = {}
        for column in additions:
            sql_type = column.type.compile(dialect=connection.dialect)
            connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {column.name} {sql_type}")
            if column.default:
                value = column.default.arg if column.default.is_scalar else datetime.now(timezone.utc)
                defaults[column.name] = value
        if defaults:
            connection.execute(table.update().values(defaults))
    if not db.scalar(select(RolePermission.role).limit(1)) and db.get(User, "u-admin"):
        _seed_employees(db)
        if db.get(InventoryBalance, "inv-a100-cn") and db.get(SalesOrder, "so-0011"):
            _seed_extensions(db)
    # 增量补齐产品经理 (PM) 岗位与跨部门协同权限，不覆盖已有业务数据与授权
    admin_perm = db.get(RolePermission, "admin")
    if admin_perm and "coordinate" not in (admin_perm.allowed_actions or ""):
        admin_perm.allowed_actions = ",".join(ACTIONS)
    if not db.get(RolePermission, "pm"):
        db.add(RolePermission(
            role="pm",
            title="产品经理(PM)",
            home_module="catalog",
            allowed_modules="dashboard,catalog,sales,ads,inventory,rma,ai_workbench",
            allowed_actions="listing,coordinate,download",
            sop_hint="负责单品全生命周期资料、Listing 与利润归因，发起并复核结案跨部门整改联动。",
        ))
    if not db.get(User, "u-pm"):
        db.add(User(
            id="u-pm",
            username="pm_chen",
            display_name="林致远 · 产品经理(PM)",
            job_title="产品经理(PM)",
            role="pm",
            home_module="catalog",
            allowed_store_ids="*",
            allowed_warehouse_ids=f"{SZ},{FBA_US},{FBA_UK}",
        ))
    if not db.get(HandoffTodo, "todo-seed-18") and db.get(Store, US):
        db.add(HandoffTodo(
            id="todo-seed-18",
            target_role="pm",
            source_role="sales_cs",
            target_module="ai_workbench",
            target_tab="agents",
            ref_type="COORD",
            ref_id="COORD-A100",
            title="COORD-A100 A100 尺寸退货跨部门整改单待跟进验收",
            store_id=US,
            created_at=datetime(2026, 12, 11, 9, 18, tzinfo=timezone.utc),
        ))
    for sku in db.scalars(select(SKU).where(SKU.id.in_(DEMO_BARCODES.keys()))):
        attrs = json.loads(sku.attributes_json or "{}")
        if not attrs.get("barcode"):
            attrs["barcode"] = DEMO_BARCODES[sku.id]
            sku.attributes_json = json.dumps(attrs, ensure_ascii=False)
    _seed_workspace(db)
    db.commit()


def demo_reset_allowed(db: Session) -> bool:
    if not settings.demo_mode or settings.app_env != "demo":
        return False
    connection = db.connection()
    if connection.dialect.name == "mysql":
        return (connection.engine.url.database == MYSQL_DEMO
                and connection.exec_driver_sql("SELECT DATABASE()").scalar_one() == MYSQL_DEMO)
    if connection.dialect.name == "sqlite":
        # Only the default local sandbox, never the archived V2.14 source.
        path = connection.engine.url.database
        return bool(path) and Path(path).resolve() == BASE_DIR / "data" / "erp_demo.db"
    return False


def reset_and_seed(db: Session) -> dict[str, int]:
    """Explicit admin action. Deletions and sample rows commit together."""
    if not demo_reset_allowed(db):
        raise PermissionError("当前数据库禁止重置演示数据")
    for table in reversed(Base.metadata.sorted_tables):
        db.execute(table.delete())
    return seed_demo_data(db)


def initialize_empty_demo(db: Session) -> dict[str, int]:
    if not demo_reset_allowed(db):
        raise PermissionError("仅允许初始化演示库")
    init_db()
    for table in Base.metadata.sorted_tables:
        if db.execute(select(1).select_from(table).limit(1)).first():
            raise ValueError("演示库已有数据，已取消初始化")
    return seed_demo_data(db)


def seed_demo_data(db: Session | None = None) -> dict[str, int]:
    """Populate an empty schema without dropping or creating any tables."""
    own_session = db is None
    session = db or SessionLocal()
    try:
        today = date(2026, 12, 11)
        now = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)

        # 1. Users (RBAC + Store/Warehouse data scope)
        _seed_employees(session)

        # 2. Platforms & Stores (USD + GBP multi-currency demo)
        session.add_all([
            Platform(id="plat-amz", code="AMAZON", name="Amazon"),
            Platform(id="plat-shop", code="SHOPIFY", name="Shopify（预留适配）"),
        ])
        session.flush()
        session.add_all([
            Store(
                id="store-amz-us",
                platform_id="plat-amz",
                store_code="AMZ-US-MAIN",
                store_name="Amazon US 自营主店（演示）",
                marketplace="US",
                currency="USD",
                auth_status="demo_simulated",
            ),
            Store(
                id="store-amz-uk",
                platform_id="plat-amz",
                store_code="AMZ-UK-MAIN",
                store_name="Amazon UK 欧洲站（演示）",
                marketplace="UK",
                currency="GBP",
                auth_status="demo_simulated",
            ),
        ])

        # 3. Warehouses
        session.add_all([
            Warehouse(id="wh-sz-cn", code="SZ-CN", name="深圳国内中转仓（演示）", warehouse_type="local_cn"),
            Warehouse(id="wh-fba-us", code="FBA-US-ONT8", name="Amazon FBA 美西仓（模拟）", warehouse_type="fba_us"),
            Warehouse(id="wh-fba-uk", code="FBA-UK-BHX4", name="Amazon FBA 英国仓（模拟）", warehouse_type="fba_uk"),
        ])

        # 4. Suppliers
        session.add_all([
            Supplier(
                id="sup-sz-home",
                code="SUP-001",
                name="深圳优品家居供应链（演示）",
                contact_name="张经理（演示）",
                lead_time_days=14,
                on_time_rate=Decimal("0.94"),
                qc_pass_rate=Decimal("0.98"),
                currency="USD",
            ),
            Supplier(
                id="sup-yw-kit",
                code="SUP-002",
                name="义乌智造厨卫厂（演示）",
                contact_name="李主管（演示）",
                lead_time_days=20,
                on_time_rate=Decimal("0.85"),
                qc_pass_rate=Decimal("0.95"),
                currency="USD",
            ),
            Supplier(
                id="sup-gz-pet",
                code="SUP-003",
                name="广州轻旅宠物制品（演示）",
                contact_name="王总监（演示）",
                lead_time_days=12,
                on_time_rate=Decimal("0.96"),
                qc_pass_rate=Decimal("0.99"),
                currency="USD",
            ),
        ])

        # 5. Products & SKUs (Exact Doc 09 demo SKUs: SKU-A100 ~ SKU-A500)
        products_spec = [
            ("prod-100", "PRD-100", "桌面收纳架", "家居收纳", "SKU-A100", "桌面双层金属收纳架-黑色", Decimal("9.20"), Decimal("29.99"), "USD", 35, 60, "sup-sz-home"),
            ("prod-200", "PRD-200", "厨房硅胶垫", "厨房用品", "SKU-A200", "加厚防滑耐高温厨房硅胶垫-灰色", Decimal("4.80"), Decimal("18.99"), "USD", 25, 80, "sup-yw-kit"),
            ("prod-300", "PRD-300", "宠物牵引绳", "宠物用品", "SKU-A300", "反光防爆冲伸缩宠物牵引绳-5米", Decimal("5.10"), Decimal("16.99"), "USD", 40, 100, "sup-gz-pet"),
            ("prod-400", "PRD-400", "旅行收纳袋", "出行收纳", "SKU-A400", "6件套防水压缩旅行收纳袋-藏青", Decimal("6.50"), Decimal("21.99"), "GBP", 30, 50, "sup-gz-pet"),
            ("prod-500", "PRD-500", "水杯配件套装", "家居配件", "SKU-A500", "保温杯吸管硅胶保护套配件套装", Decimal("3.90"), Decimal("14.99"), "USD", 20, 50, "sup-yw-kit"),
        ]
        for pid, pcode, pname, cat, skucode, title, cost, price, curr, safety, moq, sup_id in products_spec:
            session.add(Product(id=pid, code=pcode, name=pname, category=cat, brand="DemoHome"))
        session.flush()
        for pid, pcode, pname, cat, skucode, title, cost, price, curr, safety, moq, sup_id in products_spec:
            session.add(
                SKU(
                    id=skucode.lower(),
                    sku_code=skucode,
                    product_id=pid,
                    title=title,
                    unit_cost=cost,
                    sale_price=price,
                    currency=curr,
                    safety_stock=safety,
                    moq=moq,
                    default_supplier_id=sup_id,
                    attributes_json=json.dumps({
                        "material": "演示材质",
                        "weight_g": 420,
                        "barcode": DEMO_BARCODES[skucode.lower()],
                    }, ensure_ascii=False),
                )
            )
        session.flush()

        # 6. Listings (Multi-store mapping)
        session.add_all([
            Listing(id="lst-100-us", store_id="store-amz-us", sku_id="sku-a100", asin="B0DEMO1001", msku="US-A100-BLK", title="2-Tier Metal Desk Organizer Shelf for Home Office", bullet_points="Heavy-duty steel; Easy assembly; Space-saving"),
            Listing(id="lst-200-us", store_id="store-amz-us", sku_id="sku-a200", asin="B0DEMO2001", msku="US-A200-GRY", title="Non-Slip Heat Resistant Silicone Kitchen Counter Mat", bullet_points="Food-grade silicone; Heat resistant up to 446F"),
            Listing(id="lst-300-us", store_id="store-amz-us", sku_id="sku-a300", asin="B0DEMO3001", msku="US-A300-5M", title="Reflective Retractable Dog Leash 16ft Anti-Tangle", bullet_points="One-button brake; Reflective stitching"),
            Listing(id="lst-400-uk", store_id="store-amz-uk", sku_id="sku-a400", asin="B0DEMO4001", msku="UK-A400-NVY", title="6-Piece Compression Packing Cubes Travel Organizer Bags", bullet_points="Waterproof nylon; Lightweight compression zippers"),
            Listing(id="lst-500-us", store_id="store-amz-us", sku_id="sku-a500", asin="B0DEMO5001", msku="US-A500-SET", title="Tumbler Silicone Boot & Straw Cover Accessory Kit", bullet_points="Fits 30oz & 40oz tumblers; BPA-free"),
        ])

        # 7. Inventory Balances (Doc 09 scenarios: A100 low coverage, A200 high, A300 normal, A400 stockout+ETA delay, A500 slow-moving)
        balances = [
            # SKU-A100: on_hand=22, reserved=4 => available=18 (avg daily 5 => 3.6 days < 14d lead time!)
            InventoryBalance(id="inv-a100-fba", sku_id="sku-a100", warehouse_id="wh-fba-us", on_hand=22, reserved=4, inspection_hold=0, inbound=20, damaged=0, avg_age_days=18, inbound_eta=today + timedelta(days=9)),
            InventoryBalance(id="inv-a100-cn", sku_id="sku-a100", warehouse_id="wh-sz-cn", on_hand=10, reserved=0, inspection_hold=2, inbound=0, damaged=1, avg_age_days=12),
            # SKU-A200: high stock (220 available, avg daily 3 => 73 days)
            InventoryBalance(id="inv-a200-fba", sku_id="sku-a200", warehouse_id="wh-fba-us", on_hand=228, reserved=6, inspection_hold=0, inbound=0, damaged=2, avg_age_days=68),
            # SKU-A300: healthy stock (62 available, avg daily 6 => 10.3 days + 80 inbound arriving in 4 days)
            InventoryBalance(id="inv-a300-fba", sku_id="sku-a300", warehouse_id="wh-fba-us", on_hand=68, reserved=6, inspection_hold=0, inbound=80, damaged=0, avg_age_days=21, inbound_eta=today + timedelta(days=4)),
            # SKU-A400 (UK): stockout risk + ETA delayed! (available=12, daily=4 => 3 days left, ETA delayed to +11 days)
            InventoryBalance(id="inv-a400-fba", sku_id="sku-a400", warehouse_id="wh-fba-uk", on_hand=15, reserved=3, inspection_hold=0, inbound=60, damaged=0, avg_age_days=14, inbound_eta=today + timedelta(days=11)),
            # SKU-A500: slow-moving / aging risk (310 available, daily=1 => 310 days, age 142 days!)
            InventoryBalance(id="inv-a500-fba", sku_id="sku-a500", warehouse_id="wh-fba-us", on_hand=315, reserved=2, inspection_hold=0, inbound=0, damaged=3, avg_age_days=142),
        ]
        session.add_all(balances)

        # Initial inventory transactions (audit trail)
        for idx, b in enumerate(balances, start=1):
            session.add(
                InventoryTransaction(
                    id=f"itxn-init-{idx}",
                    txn_no=f"ITXN-INIT-{idx:04d}",
                    sku_id=b.sku_id,
                    warehouse_id=b.warehouse_id,
                    txn_type="adjustment",
                    qty_delta=b.on_hand,
                    ref_type="seed_opening",
                    ref_id="SEED-V1.3",
                    request_key=f"seed-init-{b.id}",
                    operator_id="u-admin",
                    note="演示期初库存建账",
                    created_at=now - timedelta(days=30),
                )
            )

        # 8. Purchase Orders (1 approved ready for receiving demo, 1 partially received)
        po1 = PurchaseOrder(
            id="po-2026-001",
            po_no="PO-20261201-001",
            supplier_id="sup-sz-home",
            warehouse_id="wh-sz-cn",
            order_date=today - timedelta(days=10),
            expected_date=today + timedelta(days=4),
            currency="USD",
            status="approved",
            created_by="u-admin",
            items=[
                PurchaseOrderItem(id="poi-001", sku_id="sku-a100", ordered_qty=100, received_qty=0, unit_cost=Decimal("9.20")),
            ],
        )
        po2 = PurchaseOrder(
            id="po-2026-002",
            po_no="PO-20261125-002",
            supplier_id="sup-gz-pet",
            warehouse_id="wh-sz-cn",
            order_date=today - timedelta(days=16),
            expected_date=today + timedelta(days=2),
            currency="USD",
            status="partially_received",
            created_by="u-buyer",
            items=[
                PurchaseOrderItem(id="poi-002", sku_id="sku-a300", ordered_qty=100, received_qty=60, unit_cost=Decimal("5.10")),
            ],
        )
        session.add_all([po1, po2])
        session.add(PurchaseOrder(
            id="po-2026-003", po_no="PO-20261211-003", supplier_id="sup-yw-kit",
            warehouse_id="wh-sz-cn", order_date=today, expected_date=today + timedelta(days=20),
            currency="USD", status="draft", created_by="u-buyer", note="演示数据：待采购专员完善并提交",
            items=[PurchaseOrderItem(id="poi-003", sku_id="sku-a200", ordered_qty=80,
                                     received_qty=0, unit_cost=Decimal("4.80"))]))
        session.flush()
        session.add(PurchaseReceipt(
            id="rcpt-seed-002", receipt_no="RCV-20261205-002", po_id=po2.id,
            warehouse_id=po2.warehouse_id, request_key="seed-rcpt-po-002", status="posted",
            received_by="u-warehouse", received_at=now - timedelta(days=6),
            note="演示历史收货 60 件；期初库存已包含历史业务结果，历史逐笔库存流水未导入，本记录不重复过账"))
        session.flush()
        session.add(PurchaseReceiptItem(
            id="rcpti-seed-002", receipt_id="rcpt-seed-002", po_item_id="poi-002",
            sku_id="sku-a300", received_qty=60, passed_qty=60, damaged_qty=0, hold_qty=0,
            qc_status="passed", inventory_txn_nos="[]"))

        # 9. Shipments (including delayed FBA shipment for SKU-A400)
        session.add_all([
            Shipment(
                id="shp-fba-400",
                shipment_no="FBA-INB-20261201",
                shipment_type="fba_inbound",
                order_id=None,
                warehouse_id="wh-fba-uk",
                sku_id="sku-a400",
                qty=60,
                carrier="DHL-Air-Demo",
                tracking_no="DHL99887766UK",
                planned_eta=today + timedelta(days=2),
                estimated_eta=today + timedelta(days=11),
                status="delayed",
                request_key="seed-shp-fba-400",
            ),
            Shipment(
                id="shp-fba-100",
                shipment_no="FBA-INB-20261204",
                shipment_type="fba_inbound",
                order_id=None,
                warehouse_id="wh-fba-us",
                sku_id="sku-a100",
                qty=20,
                carrier="Matson-Sea-Demo",
                tracking_no="MAT44556677US",
                planned_eta=today + timedelta(days=7),
                estimated_eta=today + timedelta(days=9),
                status="shipped",
                request_key="seed-shp-fba-100",
            ),
        ])

        # 10. Sales Orders & Financial Transactions across last 14 days (previous 7d vs recent 7d)
        # Designed so SKU-A100 has slight revenue growth (+6%), but higher ad spend & refunds => contribution profit DROP!
        daily_sales_profile = [
            # (sku_id, store_id, currency, unit_price, unit_cost, prev_7d_daily, recent_7d_daily)
            ("sku-a100", "store-amz-us", "USD", Decimal("29.99"), Decimal("9.20"), 5, 5),
            ("sku-a200", "store-amz-us", "USD", Decimal("18.99"), Decimal("4.80"), 3, 3),
            ("sku-a300", "store-amz-us", "USD", Decimal("16.99"), Decimal("5.10"), 6, 6),
            ("sku-a400", "store-amz-uk", "GBP", Decimal("21.99"), Decimal("6.50"), 4, 4),
            ("sku-a500", "store-amz-us", "USD", Decimal("14.99"), Decimal("3.90"), 1, 1),
        ]

        order_seq = 1
        fin_seq = 1
        first_order_by_sku: dict[str, str] = {}
        for day_offset in range(14, 0, -1):
            d = today - timedelta(days=day_offset)
            is_recent = day_offset <= 7
            for sku_id, store_id, curr, price, cost, prev_qty, rec_qty in daily_sales_profile:
                qty = rec_qty if is_recent else prev_qty
                # Slight boost on SKU-A100 on 2 recent days so recent revenue is higher
                if sku_id == "sku-a100" and day_offset in (2, 5):
                    qty += 1
                oid = f"so-{order_seq:04d}"
                if sku_id not in first_order_by_sku:
                    first_order_by_sku[sku_id] = oid
                status = "paid" if day_offset == 1 and sku_id in ("sku-a100", "sku-a300") else "shipped"
                shipped_qty = 0 if status == "paid" else qty
                so = SalesOrder(
                    id=oid,
                    order_no=f"SO-{d.strftime('%Y%m%d')}-{order_seq:04d}",
                    platform_order_no=f"114-{1000000 + order_seq}-{2000 + order_seq}",
                    store_id=store_id,
                    order_date=d,
                    currency=curr,
                    status=status,
                    items=[
                        SalesOrderItem(
                            id=f"soi-{order_seq:04d}",
                            sku_id=sku_id,
                            ordered_qty=qty,
                            shipped_qty=shipped_qty,
                            unit_price=price,
                        )
                    ],
                )
                session.add(so)

                rev = price * qty
                cogs = cost * qty
                plat_fee = (rev * Decimal("0.15")).quantize(Decimal("0.01"))
                session.add_all([
                    FinancialTransaction(id=f"ft-{fin_seq:05d}", txn_type="revenue", store_id=store_id, sku_id=sku_id, ref_type="sales_order", ref_id=oid, amount=rev, currency=curr, txn_date=d),
                    FinancialTransaction(id=f"ft-{fin_seq+1:05d}", txn_type="cogs", store_id=store_id, sku_id=sku_id, ref_type="sales_order", ref_id=oid, amount=cogs, currency=curr, txn_date=d),
                    FinancialTransaction(id=f"ft-{fin_seq+2:05d}", txn_type="platform_fee", store_id=store_id, sku_id=sku_id, ref_type="sales_order", ref_id=oid, amount=plat_fee, currency=curr, txn_date=d),
                ])
                fin_seq += 3
                order_seq += 1
        session.flush()

        # 11. Ad Campaigns & 30 Days of AdDailyFact (SKU-A100 ACOS jumps sharply in recent 7 days!)
        campaigns = [
            AdCampaign(id="cmp-a100", store_id="store-amz-us", sku_id="sku-a100", campaign_name="SP-US-DeskShelf-Exact", daily_budget=Decimal("65.00"), currency="USD"),
            AdCampaign(id="cmp-a200", store_id="store-amz-us", sku_id="sku-a200", campaign_name="SP-US-KitchenMat-Auto", daily_budget=Decimal("25.00"), currency="USD"),
            AdCampaign(id="cmp-a300", store_id="store-amz-us", sku_id="sku-a300", campaign_name="SP-US-PetLeash-Broad", daily_budget=Decimal("30.00"), currency="USD"),
            AdCampaign(id="cmp-a400", store_id="store-amz-uk", sku_id="sku-a400", campaign_name="SP-UK-TravelBags-Exact", daily_budget=Decimal("28.00"), currency="GBP"),
        ]
        session.add_all(campaigns)
        session.flush()

        ad_seq = 1
        for day_offset in range(30, 0, -1):
            d = today - timedelta(days=day_offset)
            is_recent_7 = day_offset <= 7
            # SKU-A100: spend spikes from $22/d to $56/d while attributed sales drop from $105/d to $88/d (ACOS 21% -> 63.6%!)
            a100_spend = Decimal("56.00") if is_recent_7 else Decimal("22.00")
            a100_sales = Decimal("88.00") if is_recent_7 else Decimal("105.00")
            rows = [
                ("store-amz-us", "sku-a100", "cmp-a100", a100_spend, a100_sales, 78 if is_recent_7 else 35, 3, "USD"),
                ("store-amz-us", "sku-a200", "cmp-a200", Decimal("12.00"), Decimal("52.00"), 19, 3, "USD"),
                ("store-amz-us", "sku-a300", "cmp-a300", Decimal("16.50"), Decimal("84.00"), 26, 5, "USD"),
                ("store-amz-uk", "sku-a400", "cmp-a400", Decimal("14.00"), Decimal("66.00"), 22, 3, "GBP"),
            ]
            for store_id, sku_id, cmp_id, spend, attr_sales, clicks, orders_cnt, curr in rows:
                fid = f"ad-{ad_seq:05d}"
                session.add(
                    AdDailyFact(
                        id=fid,
                        store_id=store_id,
                        sku_id=sku_id,
                        campaign_id=cmp_id,
                        fact_date=d,
                        spend=spend,
                        attributed_sales=attr_sales,
                        clicks=clicks,
                        orders=orders_cnt,
                        currency=curr,
                        attribution_window="7d_click",
                    )
                )
                if day_offset <= 14:
                    session.add(
                        FinancialTransaction(
                            id=f"ft-ad-{ad_seq:05d}",
                            txn_type="ad_spend",
                            store_id=store_id,
                            sku_id=sku_id,
                            ref_type="ad_daily_fact",
                            ref_id=fid,
                            amount=spend,
                            currency=curr,
                            txn_date=d,
                        )
                    )
                ad_seq += 1

        # 12. Returns & Refunds (Clustered size/packaging defects on SKU-A100 in recent 7 days!)
        return_cases = [
            ("ret-001", "RMA-20261206-001", first_order_by_sku["sku-a100"], "store-amz-us", "sku-a100", 1, "size_mismatch", "架子宽度比页面标注大了 2cm，放不进我的书桌夹缝，尺寸不符", Decimal("29.99"), "USD", today - timedelta(days=5)),
            ("ret-002", "RMA-20261207-002", first_order_by_sku["sku-a100"], "store-amz-us", "sku-a100", 2, "size_mismatch", "高度和描述对不上，买了两个尺寸都不合适", Decimal("59.98"), "USD", today - timedelta(days=4)),
            ("ret-003", "RMA-20261208-003", first_order_by_sku["sku-a100"], "store-amz-us", "sku-a100", 1, "packaging_damaged", "外箱角压扁了，金属隔板有明显刮痕，包装太薄", Decimal("29.99"), "USD", today - timedelta(days=3)),
            ("ret-004", "RMA-20261209-004", first_order_by_sku["sku-a100"], "store-amz-us", "sku-a100", 1, "size_mismatch", "商品尺寸偏宽，详情页尺寸图不够清晰", Decimal("29.99"), "USD", today - timedelta(days=2)),
            ("ret-005", "RMA-20261210-005", first_order_by_sku["sku-a200"], "store-amz-us", "sku-a200", 1, "buyer_remorse", "颜色和厨房台面不太搭，自己买错了", Decimal("18.99"), "USD", today - timedelta(days=1)),
        ]
        for idx, (rid, rno, oid, sid, skuid, qty, cat, comment, amt, curr, rdate) in enumerate(return_cases, start=1):
            session.add(
                ReturnOrder(
                    id=rid,
                    return_no=rno,
                    order_id=oid,
                    store_id=sid,
                    sku_id=skuid,
                    requested_qty=qty,
                    received_qty=qty,
                    qc_sellable_qty=qty if cat == "buyer_remorse" else 0,
                    qc_damaged_qty=0 if cat == "buyer_remorse" else qty,
                    reason_category=cat,
                    customer_comment=comment,
                    status="received",
                    requested_at=datetime(rdate.year, rdate.month, rdate.day, 10, 0, tzinfo=timezone.utc),
                )
            )
            session.flush()
            rf_id = f"ref-{idx:03d}"
            session.add(
                Refund(
                    id=rf_id,
                    refund_no=f"RF-{rdate.strftime('%Y%m%d')}-{idx:03d}",
                    order_id=oid,
                    return_id=rid,
                    sku_id=skuid,
                    store_id=sid,
                    amount=amt,
                    currency=curr,
                    status="refunded",
                    request_key=f"seed-refund-{idx}",
                    created_at=datetime(rdate.year, rdate.month, rdate.day, 12, 0, tzinfo=timezone.utc),
                )
            )
            session.add(
                FinancialTransaction(
                    id=f"ft-rf-{idx:03d}",
                    txn_type="refund",
                    store_id=sid,
                    sku_id=skuid,
                    ref_type="refund",
                    ref_id=rf_id,
                    amount=amt,
                    currency=curr,
                    txn_date=rdate,
                )
            )

        session.add(
            AuditLog(
                id="aud-seed-001",
                user_id="u-admin",
                action="seed_database",
                resource_type="system",
                resource_id="SEED-V1.3",
                result="success",
                detail="初始化 V1.3 演示数据（5 SKU、2 店铺 USD/GBP、3 仓库、3 供应商、30 天广告事实、退货退款）",
                trace_id="tr-seed-init",
                created_at=now,
            )
        )
        _seed_extensions(session)
        session.flush()
        _seed_workspace(session)
        # Keep the minimal baseline fixture for isolated tests. A demo reset
        # restores the operational examples together with the original seed.
        if (settings.database_target == "demo" and settings.app_env != "test" and settings.local_demo
                and session.get_bind().url.database == MYSQL_DEMO):
            from app.seed_operations import supplement
            session.flush()
            supplement(session)
        session.commit()
        return {"skus": 5, "stores": 2, "warehouses": 3, "suppliers": 3, "orders": session.query(SalesOrder).count(), "ad_facts": ad_seq - 1}
    finally:
        if own_session:
            session.close()


if __name__ == "__main__":
    with SessionLocal() as session:
        try:
            summary = initialize_empty_demo(session)
        except (PermissionError, ValueError) as exc:
            raise SystemExit(str(exc)) from exc
    print(f"[SEED OK] Demo ERP database initialized: {summary}")
