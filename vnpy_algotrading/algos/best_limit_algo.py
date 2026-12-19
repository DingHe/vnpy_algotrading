"""最优限价算法。"""
from random import uniform

from vnpy.trader.constant import Direction, Offset
from vnpy.trader.object import TradeData, OrderData, TickData

from ..engine import AlgoEngine
from ..template import AlgoTemplate

# 实现最优限价挂单（排队吃单/Maker 策略）的具体算法类。
# BestLimitAlgo 的核心目标是在尽量不付出买卖价差（被动挂单成交）的前提下，把一笔大额委托拆分成多笔随机数量的小单，持续挂在盘口最优价位上直到全部成交：
# 紧跟盘口最优价（买一 / 卖一）
# 买入方向（Direction.LONG）时，始终尝试挂在买一价（bid_price_1）排队。
# 卖出方向（Direction.SHORT）时，始终尝试挂在卖一价（ask_price_1）排队。
# 动态撤单追价：当盘口最新买一/卖一价发生变化，导致当前挂单价格不再是最优价时，自动撤销当前挂单；待撤单完成回报到达后，在下一笔 Tick 行情中按新的最优价重新挂单。
# 随机拆单隐藏意图：每次挂单的数量在 [min_volume, max_volume] 区间内随机生成（同时不超过剩余未成交量），避免固定手数挂单暴露大单交易意图。
# 自动完结：实时监控累计成交量 self.traded，一旦达到或超过目标总量 self.volume，自动调用 self.finish() 结束算法。
class BestLimitAlgo(AlgoTemplate):
    """最优限价算法类"""
    # 算法在 VeighNa UI 界面中的显示名称，用于在算法下拉列表中识别该算法。
    display_name: str = "BestLimit 最优限价"
    # 算法的默认参数配置字典。定义了前端界面需要用户输入的两项核心参数：min_volume（最小随机挂单量）和 max_volume（最大随机挂单量）。
    # get_parameters() 也会读取这两个键的值推送给界面。
    default_setting: dict = {
        "min_volume": 0,
        "max_volume": 0,
    }
    # 需要在 UI 界面上实时监控展示的动态变量名列表。配合基类的 get_variables() 使用，让用户能实时看到算法当前挂出的委托号和挂单价格。
    variables: list = [
        "vt_orderid",
        "order_price"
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
        # 从 setting["min_volume"] 读取，表示每次拆单委托的最小挂单数量，必须大于 0。
        self.min_volume: float = setting["min_volume"]
        # 从 setting["max_volume"] 读取，表示每次拆单委托的最大挂单数量，必须不小于 min_volume。
        self.max_volume: float = setting["max_volume"]

        # 变量
        # 记录当前正在盘口挂着的活跃委托编号
        self.vt_orderid: str = ""
        # 记录当前活跃挂单的委托价格
        self.order_price: float = 0
        # 将初始状态推送到界面
        self.put_event()

        # 检查最大/最小挂单量
        if self.min_volume <= 0:
            self.write_log("最小挂单量必须大于0，算法启动失败")
            self.finish()
            return

        if self.max_volume < self.min_volume:
            self.write_log("最大挂单量必须不小于最小委托量，算法启动失败")
            self.finish()
            return

    # Tick 行情回调，是整个算法的核心驱动逻辑。
    # 仅在算法处于 RUNNING 状态时由基类 update_tick 触发。
    def on_tick(self, tick: TickData) -> None:
        """Tick行情回调"""
        # 如果是买入方向（self.direction == Direction.LONG）
        if self.direction == Direction.LONG:
            # 若 self.vt_orderid 为空（当前没有活跃挂单）
            if not self.vt_orderid:
                # 在买一价挂单
                self.buy_best_limit(tick.bid_price_1)
            # 否则（已有挂单）
            # 如果买一价已经变动，说明原挂单不再是最优价，调用 self.cancel_all() 撤销挂单。
            elif self.order_price != tick.bid_price_1:
                self.cancel_all()
        else:
        # 如果是卖出方向（否则）
            if not self.vt_orderid:
                # 在卖一价挂单
                self.sell_best_limit(tick.ask_price_1)
            elif self.order_price != tick.ask_price_1:
                self.cancel_all()
        # 推送最新状态到界面
        self.put_event()
    # 成交回报回调。由基类 update_trade 在更新完 self.traded 和 self.traded_price 后触发。
    def on_trade(self, trade: TradeData) -> None:
        """成交回调"""
        if self.traded >= self.volume:
            self.write_log(f"已交易数量：{self.traded}，总数量：{self.volume}")
            self.finish()
        else:
            self.put_event()
    # 委托回报回调
    def on_order(self, order: OrderData) -> None:
        """委托回调"""
        if not order.is_active():
            self.vt_orderid = ""
            self.order_price = 0
            self.put_event()
    # 按买一价执行一次随机数量拆单买入
    def buy_best_limit(self, bid_price_1: float) -> None:
        """最优限价买入"""
        # 计算剩余未成交数量
        volume_left: float = self.volume - self.traded
        # 生成随机委托量 rand_volume
        rand_volume: int = self.generate_rand_volume()
        # 取两者较小值
        order_volume: float = min(rand_volume, volume_left)

        self.order_price = bid_price_1
        self.vt_orderid = self.buy(
            self.order_price,
            order_volume,
            offset=self.offset
        )

    def sell_best_limit(self, ask_price_1: float) -> None:
        """最优限价卖出"""
        volume_left: float = self.volume - self.traded

        rand_volume: int = self.generate_rand_volume()
        order_volume: float = min(rand_volume, volume_left)

        self.order_price = ask_price_1
        self.vt_orderid = self.sell(
            self.order_price,
            order_volume,
            offset=self.offset
        )

    def generate_rand_volume(self) -> int:
        """随机生成委托数量"""
        rand_volume: float = uniform(self.min_volume, self.max_volume)
        return int(rand_volume)
