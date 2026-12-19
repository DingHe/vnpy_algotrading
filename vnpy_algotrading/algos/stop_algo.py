"""条件委托算法。"""
from vnpy.trader.constant import Direction, Offset, Status
from vnpy.trader.object import OrderData, TickData, TradeData

from ..engine import AlgoEngine
from ..template import AlgoTemplate

# 实现本地条件委托 / 停止单（Stop Order）的具体算法类。
# 很多国内期货/股票柜台本身不支持原生的停止单（Stop Order），或者为了避免挂单暴露意图，StopAlgo 在本地模拟了条件触发委托的功能。
# 核心场景包括突破追单（如价格向上突破阻力位时买入、向下跌破支撑位时卖出）和条件止损（如多头持仓在价格跌破止损价时卖出平仓）。
# 在 StopAlgo 中的具体工作机制为：
# 本地潜伏监控：启动后不向交易所发出任何真实委托，而是在本地监听最新成交价（tick.last_price）。
# 一次性条件触发：
# 买入方向（Direction.LONG）时：当最新价 大于等于 目标触发价（tick.last_price >= self.price）时触发。
# 卖出方向（Direction.SHORT）时：当最新价 小于等于 目标触发价（tick.last_price <= self.price）时触发。
# 一旦触发并记录了 self.vt_orderid，后续行情将不再重复发单（单次触发）。
# 超价保护与涨跌停限制：为了提高突破/止损时的成交概率，支持通过 price_add 参数在触发价基础上增加一定的滑点/超价；同时会自动检查涨跌停价（limit_up / limit_down），避免因超价导致废单。
# 状态跟踪与完结：实时记录触发后委托的状态（order_status），并在全部成交时自动结束算法。
class StopAlgo(AlgoTemplate):
    """条件委托算法类"""
    # 算法在 VeighNa UI 界面中的显示名称，用于在算法下拉列表中识别该算法。
    display_name: str = "Stop 条件委托"
    # 算法的默认参数配置字典。定义了前端界面需要用户输入的参数：price_add（触发后的委托超价幅度）。get_parameters() 会读取这个键的值推送给界面。
    default_setting: dict = {
        "price_add": 0.0
    }
    # 需要在 UI 界面上实时监控展示的动态变量名列表。配合基类的 get_variables() 使用，让用户能实时看到条件单触发后的委托号和当前委托状态。
    variables: list = [
        "vt_orderid",
        "order_status",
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
        # 从 setting["price_add"] 读取，表示条件触发后发单时使用的超价幅度（默认 0.0）。
        self.price_add: float = setting["price_add"]

        # 变量
        # 记录条件触发后发出的委托编号
        # 初始为空字符串 ""。在 on_tick 中，只要它不为空就说明条件单已经触发过了，直接跳过后续行情判断，确保只触发一次。
        self.vt_orderid: str = ""
        # 记录触发后该笔委托的最新状态（如提交中、未成交、全部成交、已撤销、拒单等 Status 枚举值）。初始为空字符串 ""，在 on_order 回调中持续更新。
        self.order_status: str | Status = ""

        self.put_event()
    # Tick 行情回调。仅在算法处于 RUNNING 状态时由基类 update_tick 触发，是条件单监控与触发发单的核心逻辑。
    def on_tick(self, tick: TickData) -> None:
        """Tick行情回调"""
        if self.vt_orderid:
            return
        # 多头条件触发
        if self.direction == Direction.LONG:
            # 检查最新成交价是否达到或突破触发价：
            if tick.last_price >= self.price:
                # 计算带超价的委托价
                price: float = self.price + self.price_add
                # 涨停板保护：如果行情包含有效的涨停价（if tick.limit_up:），则用 min(price, tick.limit_up) 将委托价限制在涨停价以内，防止因价格越界被交易所拒单。
                if tick.limit_up:
                    price = min(price, tick.limit_up)

                self.vt_orderid = self.buy(
                    price,
                    self.volume,
                    offset=self.offset
                )
                self.write_log(
                    f"停止单已触发，代码：{self.vt_symbol}，方向：{self.direction}, 价格：{self.price}，数量：{self.volume}，开平：{self.offset}")

        else:
            # 空头条件触发
            # 检查最新成交价是否达到或跌破触发价：
            if tick.last_price <= self.price:
                # 计算带超价的委托价
                price = self.price - self.price_add

                if tick.limit_down:
                    price = max(price, tick.limit_down)

                self.vt_orderid = self.sell(
                    price,
                    self.volume,
                    offset=self.offset
                )
                self.write_log(
                    f"停止单已触发，代码：{self.vt_symbol}，方向：{self.direction}, 价格：{self.price}，数量：{self.volume}，开平：{self.offset}")

        self.put_event()

    def on_order(self, order: OrderData) -> None:
        """委托回调"""
        self.order_status = order.status
        self.put_event()

    def on_trade(self, trade: TradeData) -> None:
        """成交回调"""
        if self.traded == self.volume:
            self.finish()
        self.put_event()
