"""狙击手算法。"""
from vnpy.trader.constant import Direction, Offset
from vnpy.trader.object import TradeData, OrderData, TickData

from ..engine import AlgoEngine
from ..template import AlgoTemplate

# 实现狙击手算法（被动潜伏、主动吃单 / Sniper 策略）的具体算法类
# 狙击手算法的核心特点是平时在本地静默潜伏（不往盘口挂单暴露意图），一旦盘口出现满足目标价格的对手盘流动性，就迅速主动出击吃单（Taker），并在下一笔行情到来时立即撤掉未成交残留。
# 在 SniperAlgo 中的具体工作机制为：
# 零参数、极简潜伏：无需额外的自定义参数（default_setting 为空字典），仅依赖任务本身的目标限价 self.price 和总目标量 self.volume。
# Tick 驱动、逢低/逢高精准吃单：
# 买入方向（Direction.LONG）时：持续监控卖一价，当 tick.ask_price_1 <= self.price 时，按剩余目标量与卖一挂单量（tick.ask_volume_1）的较小值发出买入委托，精准吃掉当前可见的有利对手盘。
# 卖出方向（Direction.SHORT）时：持续监控买一价，当 tick.bid_price_1 >= self.price 时，按剩余目标量与买一挂单量（tick.bid_volume_1）的较小值发出卖出委托。
# 快打快撤、不留挂单：如果在发单后、下一笔 on_tick 到来时委托仍处于活跃状态（self.vt_orderid 不为空），算法会立刻调用 self.cancel_all() 撤单，避免单子滞留在盘口暴露意图或成交在不利位置。
# 自动完结：累计成交量 self.traded 达到目标总量 self.volume 时，自动调用 self.finish() 结束算法。
class SniperAlgo(AlgoTemplate):
    """狙击手算法类"""
    # 算法在 VeighNa UI 界面中的显示名称，用于在算法下拉列表中识别该算法。
    display_name: str = "Sniper 狙击手"
    # 算法的默认参数配置字典。
    # 由于狙击手算法不需要任何额外控制参数（如拆单间隔、随机量区间等），因此为空字典。
    default_setting: dict = {}
    # 需要在 UI 界面上实时监控展示的动态变量名列表。配合基类的 get_variables() 使用，让用户能实时看到当前是否正有狙击委托在途。
    variables: list = ["vt_orderid"]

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

        # 变量
        self.vt_orderid: str = ""

        self.put_event()
    # Tick 行情回调。
    # 仅在算法处于 RUNNING 状态时由基类 update_tick 触发，是狙击手算法的核心决策与执行逻辑。
    def on_tick(self, tick: TickData) -> None:
        """Tick行情回调"""
        # 在途委托检查与快撤：if self.vt_orderid:，说明上一笔发出的狙击单尚未结束（可能没完全成交或回报未到）。
        # 此时直接调用 self.cancel_all() 撤销挂单，并提前 return 等待撤单回报，绝不重复发单。
        if self.vt_orderid:
            self.cancel_all()
            return
        # 多头狙击逻辑
        if self.direction == Direction.LONG:
            # 判断最新卖一价是否小于等于目标限价
            if tick.ask_price_1 <= self.price:
                # 计算剩余未成交量
                order_volume: float = self.volume - self.traded
                order_volume = min(order_volume, tick.ask_volume_1)
                # 发出限价买单，并将返回的委托号保存到 self.vt_orderid。
                self.vt_orderid = self.buy(
                    self.price,
                    order_volume,
                    offset=self.offset
                )
        # 空头狙击逻辑
        else:
            # 判断最新买一价是否大于等于目标限价
            if tick.bid_price_1 >= self.price:
                order_volume = self.volume - self.traded
                order_volume = min(order_volume, tick.bid_volume_1)

                self.vt_orderid = self.sell(
                    self.price,
                    order_volume,
                    offset=self.offset
                )

        self.put_event()

    def on_order(self, order: OrderData) -> None:
        """委托回调"""
        if not order.is_active():
            self.vt_orderid = ""
            self.put_event()

    def on_trade(self, trade: TradeData) -> None:
        """成交回调"""
        if self.traded >= self.volume:
            self.write_log(f"已交易数量：{self.traded}，总数量：{self.volume}")
            self.finish()
        else:
            self.put_event()
