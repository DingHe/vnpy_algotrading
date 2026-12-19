"""冰山算法。"""
from vnpy.trader.constant import Direction, Offset
from vnpy.trader.object import TradeData, OrderData, TickData

from ..engine import AlgoEngine
from ..template import AlgoTemplate

# 实现冰山委托（Iceberg Order）的具体算法类。
# 冰山委托的核心目的是在进行大额交易时隐藏真实意图，避免对盘口造成剧烈冲击（吓跑对手盘或被抢跑）。
# 它像冰山一样，只向市场暴露一小部分委托量（水面上的部分），而将绝大部分委托量隐藏在本地（水面下的部分）
# 在 IcebergAlgo 中的具体工作机制为：
# 固定价格、分批暴露挂单：按照用户指定的目标限价 self.price，每次最多只在盘口挂出 display_volume（露出数量）的子委托单，直到累计成交量 self.traded 达到目标总量 self.volume。
# 定时驱动检查（而非 Tick 驱动）：不同于 BestLimitAlgo 依赖 on_tick 驱动，本类通过 on_timer 按 interval（秒）为周期进行轮询：
# 当前无挂单时：按剩余未成交量与 display_volume 的较小值发出新一笔子委托。
# 当前有挂单时：检查盘口是否出现“穿价未成交”的异常情况（如买单价格已经高于等于卖一价），若是则视为旧委托可能丢失/卡单，执行强制撤单以便下个周期重挂。
# 自动完结：当所有分批委托累计成交达到目标总量时，自动调用 self.finish() 结束算法。
class IcebergAlgo(AlgoTemplate):
    """冰山算法类"""
    # 算法在 VeighNa UI 界面中的显示名称，用于在算法下拉列表中识别该算法
    display_name: str = "Iceberg 冰山"
    # 算法的默认参数配置字典。定义了前端界面需要用户输入的两项核心参数：display_volume（单次露出挂单数量）和 interval（定时器检查间隔秒数）。
    # get_parameters() 会读取这两个键的值推送给界面。
    default_setting: dict = {
        "display_volume": 0.0,
        "interval": 0
    }
    # 需要在 UI 界面上实时监控展示的动态变量名列表。
    # 配合基类的 get_variables() 使用，让用户能实时看到当前的定时计数器和当前挂出的委托号。
    variables: list = [
        "timer_count",
        "vt_orderid"
    ]

    def __init__(
        self,
        algo_engine: AlgoEngine,
        algo_name: str,
        vt_symbol: str,
        direction: Direction,
        offset: Offset,
        price: float,
        volume: float,
        setting: dict
    ) -> None:
        """构造函数"""
        super().__init__(algo_engine, algo_name, vt_symbol, direction, offset, price, volume, setting)

        # 参数
        # 从 setting["display_volume"] 读取，表示每次向市场露出（挂出）的单笔委托数量，即“水面上的冰山”。
        self.display_volume: float = setting["display_volume"]
        # 表示算法执行检查/发单的时间间隔（单位：秒）。例如设为 5，则每 5 秒触发一次发单或异常撤单检查。
        self.interval: int = setting["interval"]

        # 变量
        # 定时计数器，初始为 0。因为引擎每秒触发一次 on_timer，每次触发该值加 1，达到 self.interval 后归零并执行核心逻辑。
        self.timer_count: int = 0
        # 记录当前正在盘口挂着的活跃子委托编号
        self.vt_orderid: str = ""

        self.put_event()
    # 委托回报回调。由基类 update_order 在维护完 self.active_orders 后触发。
    def on_order(self, order: OrderData) -> None:
        """委托回调"""
        msg: str = f"委托号：{order.vt_orderid}，委托状态：{order.status.value}"
        self.write_log(msg)
        # 判断 if not order.is_active():（委托状态变为全部成交、已撤销或拒单等非活跃状态）
        # 若委托已结束，将 self.vt_orderid 重置为 "" 并调用 self.put_event() 推送更新，这样在下一次 on_timer 达到间隔时就会继续发出下一批子委托。
        if not order.is_active():
            self.vt_orderid = ""
            self.put_event()
    # 成交回报回调。由基类 update_trade 在更新完 self.traded 和 self.traded_price 后触发。
    def on_trade(self, trade: TradeData) -> None:
        """成交回调"""
        if self.traded >= self.volume:
            self.write_log(f"已交易数量：{self.traded}，总数量：{self.volume}")
            self.finish()
        else:
            self.put_event()
    # 定时回调（引擎每秒调用一次，且仅在算法处于 RUNNING 状态时触发），是冰山算法的核心驱动逻辑。
    def on_timer(self) -> None:
        """定时回调"""
        self.timer_count += 1
        # 如果 self.timer_count < self.interval，仅调用 self.put_event() 刷新界面计数后直接 return；
        # 否则将 self.timer_count 归零，继续执行后续逻辑。
        if self.timer_count < self.interval:
            self.put_event()
            return

        self.timer_count = 0
        # 获取行情
        tick: TickData | None = self.get_tick()
        if not tick:
            return

        # 当委托完成后，发起新的委托
        # 情况 A：当前无活跃挂单（if not self.vt_orderid:）—— 发起新委托
        if not self.vt_orderid:
            order_volume: float = self.volume - self.traded
            # 与露出量取较小值
            order_volume = min(order_volume, self.display_volume)

            if self.direction == Direction.LONG:
                self.vt_orderid = self.buy(
                    self.price,
                    order_volume,
                    offset=self.offset
                )
            else:
                self.vt_orderid = self.sell(
                    self.price,
                    order_volume,
                    offset=self.offset
                )
        # 否则检查撤单
        # 情况 B：当前已有活跃挂单（else:）—— 异常穿价强制撤单：
        else:
            if self.direction == Direction.LONG:
                # 如果最新卖一价 tick.ask_price_1 <= self.price（正常情况下，买单价格高于等于卖一价应该立刻成交；如果此时仍挂着未成，说明可能发生了柜台回报丢失或委托异常），
                # 则调用 self.cancel_order(self.vt_orderid) 撤单，清空 self.vt_orderid = "" 并记录告警日志。
                if tick.ask_price_1 <= self.price:
                    self.cancel_order(self.vt_orderid)
                    self.vt_orderid = ""
                    self.write_log("最新Tick卖一价，低于买入委托价格，之前委托可能丢失，强制撤单")
            else:
                # 如果最新买一价 tick.bid_price_1 >= self.price，同理认为委托可能丢失，执行强制撤单、清空 self.vt_orderid 并记录告警日志。
                if tick.bid_price_1 >= self.price:
                    self.cancel_order(self.vt_orderid)
                    self.vt_orderid = ""
                    self.write_log("最新Tick买一价，高于卖出委托价格，之前委托可能丢失，强制撤单")

        self.put_event()
