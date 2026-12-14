#Steven Ou, Brandon Cho
import heapq
import math
import random
import statistics
from collections import deque

# ==============================================================================
# GLOBAL PROGRAM CONSTANTS
# ==============================================================================
NUM_ELEVATORS_LIST = [2, 3, 4]   # Configurations to evaluate (Hypothesis: N = 3)
NUM_FLOORS = 7                   # Floors 0 (Basement) through 6; Lobby = Floor 1
LOBBY_FLOOR = 1
SIM_DURATION = 7200.0            # 2-hour early-morning peak window (seconds)
PASS_FLOOR_TIME = 10.0           # Time to pass through a floor without stopping (s)
STOP_FLOOR_TIME = 15.0           # Time to traverse a segment when stopping (s)
BOARD_TIME = 2.0                 # Boarding time per guest (FCFS) (s)
EXIT_TIME = 2.0                  # Alighting time per guest (LIFO) (s)
MEAN_INTERARRIVAL = 30.0         # Exponential interarrival mean (lambda = 2/min) (s)
TRACE_EVENTS = 30                # Number of initial events printed in the trace
RANDOM_SEED = 42                 # Fixed seed for reproducibility


class Guest:
    """Represents a hotel guest traveling to Floor 1 (Main Lobby)."""
    def __init__(self, guest_id: int, origin_floor: int, arrival_time: float):
        self.guest_id = guest_id
        self.origin_floor = origin_floor
        self.arrival_time = arrival_time


class Elevator:
    """Entry in the shared Elevator Master List."""
    def __init__(self, elevator_id: int):
        self.elevator_id = elevator_id
        self.current_floor = LOBBY_FLOOR
        self.target_floor = None
        self.direction = "NONE"          # "UP", "DOWN", or "NONE"
        self.status = "IDLE"             # "MOVING", "BOARDING", "ALIGHTING", or "IDLE"
        self.list_location = f"DEL[{LOBBY_FLOOR}]"
        self.assigned_calls = set()      # Floors assigned to this elevator
        self.passenger_stack = []        # LIFO stack of onboard Guest objects


class HotelElevatorSimulation:
    def __init__(self, num_elevators: int, seed: int = RANDOM_SEED, enable_trace: bool = False):
        self.num_elevators = num_elevators
        self.rng = random.Random(seed)
        self.enable_trace = enable_trace

        # Simulation clock and event counters
        self.clock = 0.0
        self.event_count = 0
        self.next_guest_id = 1
        self.event_seq = 0  # Tie-breaker for heap ordering

        # Single Future Event List (FEL): min-heap of (time, seq, event_type, payload)
        self.fel = []

        # Seven Delayed Event Lists: DEL[0] through DEL[6]
        self.dels = {f: set() for f in range(NUM_FLOORS)}

        # Shared Elevator Master List (1..N)
        self.master_list = {}
        for k in range(1, num_elevators + 1):
            elev = Elevator(k)
            self.master_list[k] = elev
            self.dels[LOBBY_FLOOR].add(k)

        # Per-floor FCFS waiting queues and hall call flags
        self.floor_queues = {f: deque() for f in range(NUM_FLOORS)}
        self.hall_calls = {f: False for f in range(NUM_FLOORS)}

        # Collected primary metric: System Time (T_sys = t_exit - t_arrival)
        self.system_times = []
        self.trace_lines = []

    # --------------------------------------------------------------------------
    # Helper Methods: FEL / DEL Management & Traffic Generation
    # --------------------------------------------------------------------------
    def schedule_fel(self, event_time: float, event_type: str, payload=None):
        self.event_seq += 1
        heapq.heappush(self.fel, (event_time, self.event_seq, event_type, payload))

    def move_to_del(self, elev: Elevator, floor: int):
        elev.current_floor = floor
        elev.list_location = f"DEL[{floor}]"
        self.dels[floor].add(elev.elevator_id)

    def remove_from_del(self, elev: Elevator):
        self.dels[elev.current_floor].discard(elev.elevator_id)
        elev.list_location = "FEL"

    def sample_origin_floor(self) -> int:
        # 10% Basement (Floor 0), 90% Upper Floors 2-6 (18% each)
        r = self.rng.random()
        if r < 0.10:
            return 0
        return self.rng.choice([2, 3, 4, 5, 6])

    def sample_interarrival(self) -> float:
        return self.rng.expovariate(1.0 / MEAN_INTERARRIVAL)

    def needs_stop_at(self, elev: Elevator, floor: int) -> bool:
        if floor in elev.assigned_calls:
            return True
        if floor == LOBBY_FLOOR and len(elev.passenger_stack) > 0:
            return True
        return False

    def next_target_floor(self, elev: Elevator):
        """Determine next destination floor based on onboard passengers and assigned calls."""
        targets = set(elev.assigned_calls)
        if elev.passenger_stack:
            targets.add(LOBBY_FLOOR)
        if not targets:
            return None

        # Continue in current direction if targets exist ahead
        if elev.direction == "UP":
            above = [f for f in targets if f > elev.current_floor]
            if above:
                return min(above)
        elif elev.direction == "DOWN":
            below = [f for f in targets if f < elev.current_floor]
            if below:
                return max(below)

        # Otherwise head toward the highest assigned call (or Lobby if carrying passengers)
        if elev.assigned_calls:
            return max(elev.assigned_calls)
        return LOBBY_FLOOR

    def dispatch_next_segment(self, elev: Elevator, start_time: float):
        """Schedule ELEVATOR_k_EVENT on the FEL for the next 1-floor movement segment."""
        target = self.next_target_floor(elev)
        if target is None:
            self.apply_idle_policy(elev, start_time)
            return

        elev.target_floor = target
        if target > elev.current_floor:
            elev.direction = "UP"
            next_floor = elev.current_floor + 1
        elif target < elev.current_floor:
            elev.direction = "DOWN"
            next_floor = elev.current_floor - 1
        else:
            # Already at target floor
            self.handle_stop_at_floor(elev, elev.current_floor, start_time)
            return

        self.remove_from_del(elev)
        elev.status = "MOVING"
        segment_time = STOP_FLOOR_TIME if self.needs_stop_at(elev, next_floor) else PASS_FLOOR_TIME
        self.schedule_fel(
            start_time + segment_time,
            f"ELEVATOR_{elev.elevator_id}_EVENT",
            {"elevator_id": elev.elevator_id, "next_floor": next_floor},
        )

    # --------------------------------------------------------------------------
    # Central Dispatcher & Empty Elevator Idle Policy
    # --------------------------------------------------------------------------
    def central_dispatcher(self, floor: int):
        # Step 1: Prevent duplicate dispatch if floor is already assigned
        for elev in self.master_list.values():
            if floor in elev.assigned_calls:
                return

        # Step 2: Check for a MOVING elevator on the FEL heading toward floor in matching direction
        call_dir = "UP" if floor == 0 else "DOWN"
        for elev in self.master_list.values():
            if elev.status == "MOVING" and elev.list_location == "FEL":
                if call_dir == "DOWN" and elev.direction == "DOWN" and elev.current_floor > floor:
                    elev.assigned_calls.add(floor)
                    return
                if call_dir == "UP" and elev.direction == "UP" and elev.current_floor < floor:
                    elev.assigned_calls.add(floor)
                    return

        # Step 3: Select nearest IDLE elevator sitting on any DEL
        idle_elevators = [e for e in self.master_list.values() if e.status == "IDLE"]
        if idle_elevators:
            chosen = min(idle_elevators, key=lambda e: (abs(e.current_floor - floor), e.elevator_id))
            chosen.assigned_calls.add(floor)
            self.dispatch_next_segment(chosen, self.clock)
            return

        # Step 4: All elevators busy; leave hall_calls[floor] active until one empties

    def apply_idle_policy(self, elev: Elevator, current_time: float):
        """Empty Elevator Idle Policy: claim highest waiting upper floor, or Floor 0, else IDLE on DEL."""
        assigned_anywhere = set().union(*(e.assigned_calls for e in self.master_list.values()))
        pending = [f for f in range(NUM_FLOORS) if self.hall_calls[f] and f not in assigned_anywhere]

        if pending:
            upper_pending = [f for f in pending if f >= 2]
            next_call = max(upper_pending) if upper_pending else 0
            elev.assigned_calls.add(next_call)
            self.dispatch_next_segment(elev, current_time)
        else:
            elev.status = "IDLE"
            elev.direction = "NONE"
            elev.target_floor = None
            self.move_to_del(elev, elev.current_floor)

    # --------------------------------------------------------------------------
    # Event Handlers
    # --------------------------------------------------------------------------
    def handle_customer_arrival(self, floor: int):
        guest = Guest(self.next_guest_id, floor, self.clock)
        self.next_guest_id += 1
        self.floor_queues[floor].append(guest)
        self.hall_calls[floor] = True

        # Schedule next arrival if within 2-hour window
        next_t = self.clock + self.sample_interarrival()
        if next_t <= SIM_DURATION:
            self.schedule_fel(next_t, "CUSTOMER_ARRIVAL", {"floor": self.sample_origin_floor()})

        self.central_dispatcher(floor)

    def handle_stop_at_floor(self, elev: Elevator, floor: int, start_time: float):
        """Remove elevator from FEL, place on DEL[floor], process alighting/boarding, then depart."""
        self.move_to_del(elev, floor)
        service_clock = start_time

        # 1. Alighting at Floor 1 (LIFO order)
        if floor == LOBBY_FLOOR and elev.passenger_stack:
            elev.status = "ALIGHTING"
            while elev.passenger_stack:
                guest = elev.passenger_stack.pop()
                service_clock += EXIT_TIME
                self.system_times.append(service_clock - guest.arrival_time)

        # 2. Boarding at Floor f (FCFS order)
        if self.floor_queues[floor]:
            elev.status = "BOARDING"
            while self.floor_queues[floor]:
                guest = self.floor_queues[floor].popleft()
                service_clock += BOARD_TIME
                elev.passenger_stack.append(guest)
            self.hall_calls[floor] = False

        elev.assigned_calls.discard(floor)

        # 3. Depart if passengers onboard or calls assigned; otherwise apply Idle Policy
        if elev.passenger_stack or elev.assigned_calls:
            self.dispatch_next_segment(elev, service_clock)
        else:
            self.apply_idle_policy(elev, service_clock)

    def handle_elevator_event(self, elevator_id: int, next_floor: int):
        elev = self.master_list[elevator_id]
        elev.current_floor = next_floor

        if self.needs_stop_at(elev, next_floor):
            self.handle_stop_at_floor(elev, next_floor, self.clock)
        else:
            # Passing through without stopping: remain on FEL
            self.dispatch_next_segment(elev, self.clock)

    # --------------------------------------------------------------------------
    # Trace Formatting & Main Loop
    # --------------------------------------------------------------------------
    def record_trace(self, event_type: str, detail: str):
        lines = [f"Event #{self.event_count:02d} | CLOCK: {self.clock:7.2f} s | {event_type} ({detail})"]
        for k in range(1, self.num_elevators + 1):
            e = self.master_list[k]
            lines.append(
                f"  [Elevator {k} | Floor {e.current_floor} | Dir: {e.direction:<4} | "
                f"Status: {e.status:<9} | List: {e.list_location:<6} | Onboard: {len(e.passenger_stack)}]"
            )
        q_str = " ".join(f"F{f}:{len(self.floor_queues[f])}" for f in range(NUM_FLOORS))
        lines.append(f"  Floor Queues -> {q_str}")
        self.trace_lines.append("\n".join(lines))

    def run(self):
        # Seed initial CUSTOMER_ARRIVAL
        first_t = self.sample_interarrival()
        if first_t <= SIM_DURATION:
            self.schedule_fel(first_t, "CUSTOMER_ARRIVAL", {"floor": self.sample_origin_floor()})

        while self.fel:
            event_time, _, event_type, payload = heapq.heappop(self.fel)
            self.clock = event_time
            self.event_count += 1

            if event_type == "CUSTOMER_ARRIVAL":
                self.handle_customer_arrival(payload["floor"])
                detail = f"Floor {payload['floor']}"
            else:
                self.handle_elevator_event(payload["elevator_id"], payload["next_floor"])
                detail = f"Arrived Floor {payload['next_floor']}"

            if self.enable_trace and self.event_count <= TRACE_EVENTS:
                self.record_trace(event_type, detail)

        mean_t = statistics.mean(self.system_times) if self.system_times else 0.0
        std_t = statistics.stdev(self.system_times) if len(self.system_times) > 1 else 0.0
        return {
            "N": self.num_elevators,
            "served": len(self.system_times),
            "mean_t_sys": mean_t,
            "std_t_sys": std_t,
            "max_t_sys": max(self.system_times) if self.system_times else 0.0,
            "system_times": self.system_times,
        }


def print_ascii_histogram(times, bin_width=15.0):
    if not times:
        return
    max_val = max(times)
    num_bins = int(math.ceil(max_val / bin_width))
    counts = [0] * num_bins
    for t in times:
        idx = min(int(t // bin_width), num_bins - 1)
        counts[idx] += 1
    max_count = max(counts) or 1
    for i, c in enumerate(counts):
        lo, hi = i * bin_width, (i + 1) * bin_width
        bar = "#" * int((c / max_count) * 40)
        print(f"  {lo:5.0f}-{hi:5.0f} s | {bar:<40} ({c})")


if __name__ == "__main__":
    print("=== SIMULATION EVENT TRACE (N = 3, FIRST 30 EVENTS) ===\n")
    sim_trace = HotelElevatorSimulation(num_elevators=3, seed=RANDOM_SEED, enable_trace=True)
    sim_trace.run()
    print("\n".join(sim_trace.trace_lines))

    print("\n=== PERFORMANCE SUMMARY (SIM_DURATION = 7200 s) ===")
    print(f"{'N':<4} | {'Guests Served':<13} | {'Mean T_sys (s)':<15} | {'Std Dev (s)':<12} | {'Target <= 90s'}")
    print("-" * 68)
    for n in NUM_ELEVATORS_LIST:
        sim = HotelElevatorSimulation(num_elevators=n, seed=RANDOM_SEED, enable_trace=False)
        res = sim.run()
        status = "PASS" if res["mean_t_sys"] <= 90.0 else "FAIL"
        print(f"{res['N']:<4} | {res['served']:<13} | {res['mean_t_sys']:<15.2f} | {res['std_t_sys']:<12.2f} | {status}")

    print("\n=== SYSTEM TIME FREQUENCY HISTOGRAM (N = 3) ===")
    print_ascii_histogram(sim_trace.system_times, bin_width=15.0)