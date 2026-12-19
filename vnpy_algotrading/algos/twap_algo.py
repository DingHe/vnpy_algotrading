"""TWAP 时间加权平均算法。"""
from vnpy.trader.utility import round_to
from vnpy.trader.constant import Direction, Offset
from vnpy.trader.object import TradeData, TickData, ContractData

from ..engine import AlgoEngine
from ..template import AlgoTemplate

# 实现 TWAP（Time Weighted Average Price，时间加权平均价格） 的具体算法类。
# TWAP 算法的核心目的是将一笔大额订单均匀地切分到指定的时间段内分批执行，从而平滑市场冲击、降低交易滑点，使最终的平均成交价格尽可能接近这段时间内的市场时间加权平均价。
# 在 TwapAlgo 中的具体工作机制为：
# 按时间均匀拆单：根据用户设定的总执行时间 time（秒）和发单间隔 interval（秒），自动计算出总切分次数 time / interval，进而得出每次应该发出的单笔委托数量 order_volume，并按合约最小交易单位（contract.min_volume）进行取整。
# 定时器驱动执行：通过 on_timer 每秒计数。每达到一次 interval 间隔时，先撤销上一轮可能残留的挂单（cancel_all()），再获取最新盘口行情。
# 带限价保护的发单：
# 买入方向（Direction.LONG）时：只有当最新卖一价 小于等于 目标限价（tick.ask_price_1 <= self.price）时才发出买单。
# 卖出方向（Direction.SHORT）时：只有当最新买一价 大于等于 目标限价（tick.bid_price_1 >= self.price）时才发出卖单。
# 双重完结机制：满足以下任意一个条件即调用 self.finish() 结束算法：
# 累计成交量达到目标总量（self.traded >= self.volume）。
# 累计执行时间耗尽（self.total_count >= self.time）。
class TwapAlgo(AlgoTemplate):
    """TWAP算法类"""
    # 算法在 VeighNa UI 界面中的显示名称，用于在算法下拉列表中识别该算法。
    display_name: str = "TWAP 时间加权平均"
    # 算法的默认参数配置字典。定义了前端界面需要用户输入的两项核心参数：time（算法总执行时间，默认 600 秒即 10 分钟）和 interval（每次发单的时间间隔，默认 60 秒即 1 分钟）
    default_setting: dict = {
        "time": 600,
        "interval": 60
    }
    # 需要在 UI 界面上实时监控展示的动态变量名列表。配合基类的 get_variables() 使用，让用户能实时看到计算出的单笔委托量、当前间隔计时以及总已运行秒数。
    variables: list = [
        "order_volume",
        "timer_count",
        "total_count"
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
        # 从 setting["time"] 读取，表示整个 TWAP 算法的计划总执行时长（单位：秒）。一旦总运行秒数 total_count 达到此值，算法将强制结束。
        self.time: int = setting["time"]
        # 从 setting["interval"] 读取，表示每次检查盘口并发单的时间间隔（单位：秒）。
        self.interval: int = setting["interval"]

        # 变量
        # 算法在每个执行周期内计划发出的单笔委托数量。
        # 由总数量除以切分次数得出：self.volume / (self.time / self.interval)。
        self.order_volume: float = self.volume / (self.time / self.interval)
        contract: ContractData | None = self.get_contract()
        if contract:
            self.order_volume = round_to(self.order_volume, contract.min_volume)
        # 间隔计时器，初始为 0。每秒加 1，达到 self.interval 后归零并触发一次拆单检查
        self.timer_count: int = 0
        # 总运行时间计时器，初始为 0。每秒加 1（不会归零），用于判断是否已达到 self.time 设定的总时长。
        self.total_count: int = 0

        self.put_event()
    # 成交回报回调。由基类 update_trade 在更新完 self.traded 和 self.traded_price 后触发。
    def on_trade(self, trade: TradeData) -> None:
        """成交回调"""
        if self.traded >= self.volume:
            self.write_log(f"已交易数量：{self.traded}，总数量：{self.volume}")
            self.finish()
        else:
            self.put_event()
    # 定时回调（引擎每秒调用一次，且仅在算法处于 RUNNING 状态时触发），是 TWAP 算法的核心调度与执行逻辑。
    def on_timer(self) -> None:
        """定时回调"""
        self.timer_count += 1
        self.total_count += 1
        self.put_event()
        # 总时间到期检查：如果 self.total_count >= self.time，输出日志 "执行时间已结束，停止算法"，
        # 调用 self.finish() 结束算法并直接 return。
        if self.total_count >= self.time:
            self.write_log("执行时间已结束，停止算法")
            self.finish()
            return
        # 间隔时间检查：如果 self.timer_count < self.interval，
        # 说明还没到本轮发单时间，直接 return；否则将 self.timer_count 归零，进入本轮发单逻辑。
        if self.timer_count < self.interval:
            return
        self.timer_count = 0
        # 获取最新行情：调用 self.get_tick() 获取当前合约的 Tick 快照；如果行情为空，直接 return。
        tick: TickData | None = self.get_tick()
        if not tick:
            return
        # 清理残留挂单：调用 self.cancel_all() 撤销上一轮尚未成交的活跃挂单，避免多个周期的挂单叠加导致超买或超卖。
        self.cancel_all()
        # 计算剩余未成交量
        left_volume: float = self.volume - self.traded
        order_volume: float = min(self.order_volume, left_volume)
        # 多头方向
        if self.direction == Direction.LONG:
            # 检查最新卖一价 tick.ask_price_1 <= self.price
            if tick.ask_price_1 <= self.price:
                self.buy(self.price, order_volume, offset=self.offset)
        else:
            # 检查最新买一价 tick.bid_price_1 >= self.price，满足条件时调用基类 self.sell(self.price, order_volume, offset=self.offset) 发出限价卖单。
            if tick.bid_price_1 >= self.price:
                self.sell(self.price, order_volume, offset=self.offset)
