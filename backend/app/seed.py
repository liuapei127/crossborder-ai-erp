from __future__ import annotations

"""
公共演示数据初始化脚本（严格对齐资料包 09：模拟业务数据与演示场景包）。
可独立运行：`uv run python -m app.seed`
每次运行会清空并重建一套跨模块完全连贯的演示数据，确保 12 分钟领导演示可复现。
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json

from sqlalchemy.orm import Session

from app.core.database import Base, SessionLocal, engine
from app.models.entities import (
    AdCampaign,
    AdDailyFact,
    AuditLog,
    FinancialTransaction,
    InventoryBalance,
    InventoryTransaction,
    Listing,
    Platform,
    Product,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReceipt,
    PurchaseReceiptItem,
    Refund,
    ReturnOrder,
    SKU,
    SalesOrder,
    SalesOrderItem,
    Shipment,
    Store,
    Supplier,
    User,
    Warehouse,
)


def reset_and_seed(db: Session | None = None) -> dict[str, int]:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)

    own_session = db is None
    session = db or SessionLocal()
    try:
        today = date(2026, 12, 11)
        now = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)

        # 1. Users (RBAC + Store/Warehouse data scope)
        users = [
            User(
                id="u-admin",
                username="admin",
                display_name="管理员（全模块总控）",
                role="admin",
                allowed_store_ids="*",
                allowed_warehouse_ids="*",
            ),
            User(
                id="u-us-ops",
                username="us_ops",
                display_name="美区运营（仅限 US 店铺）",
                role="operator",
                allowed_store_ids="store-amz-us",
                allowed_warehouse_ids="wh-sz-cn,wh-fba-us",
            ),
            User(
                id="u-buyer",
                username="buyer",
                display_name="采购专员",
                role="buyer",
                allowed_store_ids="*",
                allowed_warehouse_ids="wh-sz-cn,wh-fba-us,wh-fba-uk",
            ),
            User(
                id="u-warehouse",
                username="warehouse",
                display_name="国内仓主管（仅限 SZ-CN）",
                role="warehouse",
                allowed_store_ids="*",
                allowed_warehouse_ids="wh-sz-cn",
            ),
            User(
                id="u-finance",
                username="finance",
                display_name="财务售后专员",
                role="finance",
                allowed_store_ids="*",
                allowed_warehouse_ids="*",
            ),
        ]
        session.add_all(users)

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
                    attributes_json=json.dumps({"material": "演示材质", "weight_g": 420}, ensure_ascii=False),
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
        session.commit()
        return {"skus": 5, "stores": 2, "warehouses": 3, "suppliers": 3, "orders": order_seq - 1, "ad_facts": ad_seq - 1}
    finally:
        if own_session:
            session.close()


if __name__ == "__main__":
    summary = reset_and_seed()
    print(f"[SEED OK] Demo ERP database initialized: {summary}")
