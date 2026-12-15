# Steven Ou, Brandon Cho
import heapq
import math
import random
import statistics
from collections import deque

# ==============================================================================
# GLOBAL PROGRAM CONSTANTS
# ==============================================================================
NUM_ELEVATORS_LIST = [2, 3, 4]  # Configurations to evaluate (Hypothesis: N = 3)
NUM_FLOORS = 7  # Floors 0 (Basement) through 6; Lobby = Floor 1
LOBBY_FLOOR = 1
SIM_DURATION = 7200.0  # 2-hour early-morning peak window (seconds)
PASS_FLOOR_TIME = 10.0  # Time to pass through a floor without stopping (s)
STOP_FLOOR_TIME = 15.0  # Time to traverse a segment when stopping (s)
BOARD_TIME = 2.0  # Boarding time per guest (FCFS) (s)
EXIT_TIME = 2.0  # Alighting time per guest (LIFO) (s)
MEAN_INTERARRIVAL = 30.0  # Exponential interarrival mean (lambda = 2/min) (s)
TRACE_EVENTS = 30  # Number of initial events printed in the trace
RANDOM_SEED = 42  # Fixed seed for reproducibility


class Guest:
    """Represents a hotel guest traveling to Floor 1 (Main Lobby)."""

    def __init__(self, guest_id: int, origin_floor: int, arrival_time: float):
        self.guest_id = guest_id
        self.origin_floor = origin_floor
        self.arrival_time = arrival_time

    def __repr__(self):
        return f"G{self.guest_id}(F{self.origin_floor})"


class Elevator:
    """Entry in the shared Elevator Master List."""

    def __init__(self, elevator_id: int):
        self.elevator_id = elevator_id
        self.current_floor = LOBBY_FLOOR
        self.target_floor = None
        self.direction = "NONE"  # "UP", "DOWN", or "NONE"
        self.status = "IDLE"  # "MOVING", "BOARDING", "ALIGHTING", or "IDLE"
        self.list_location = f"DEL[{LOBBY_FLOOR}]"
        self.assigned_calls = set()  # Floors assigned to this elevator
        self.passenger_stack = []  # LIFO stack of onboard Guest objects


class HotelElevatorSimulation:
    def __init__(
        self, num_elevators: int, seed: int = RANDOM_SEED, enable_trace: bool = False
    ):
        self.num_elevators = num_elevators
        self.rng = random.Random(seed)
        self.enable_trace = enable_trace

        self.clock = 0.0
        self.event_count = 0
        self.next_guest_id = 1
        self.event_seq = 0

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

        self.system_times = []
        self.trace_lines = []

    # --------------------------------------------------------------------------
    # FEL / DEL Management & Traffic Generation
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
        targets = set(elev.assigned_calls)
        if elev.passenger_stack:
            targets.add(LOBBY_FLOOR)
        if not targets:
            return None

        if elev.direction == "UP":
            above = [f for f in targets if f > elev.current_floor]
            if above:
                return min(above)
        elif elev.direction == "DOWN":
            below = [f for f in targets if f < elev.current_floor]
            if below:
                return max(below)

        if elev.assigned_calls:
            return max(elev.assigned_calls)
        return LOBBY_FLOOR

    def dispatch_next_segment(
        self, elev: Elevator, start_time: float, action_notes: list
    ):
        """Place ELEVATOR_k_EVENT on the FEL when starting/continuing movement."""
        target = self.next_target_floor(elev)
        if target is None:
            self.apply_idle_policy(elev, start_time, action_notes)
            return

        elev.target_floor = target
        if target > elev.current_floor:
            elev.direction = "UP"
            next_floor = elev.current_floor + 1
        elif target < elev.current_floor:
            elev.direction = "DOWN"
            next_floor = elev.current_floor - 1
        else:
            self.handle_stop_at_floor(
                elev, elev.current_floor, start_time, action_notes
            )
            return

        self.remove_from_del(elev)
        elev.status = "MOVING"
        will_stop = self.needs_stop_at(elev, next_floor)
        segment_time = STOP_FLOOR_TIME if will_stop else PASS_FLOOR_TIME
        arrival_t = start_time + segment_time

        self.schedule_fel(
            arrival_t,
            f"ELEVATOR_{elev.elevator_id}_EVENT",
            {
                "elevator_id": elev.elevator_id,
                "from_floor": elev.current_floor,
                "next_floor": next_floor,
                "will_stop": will_stop,
            },
        )
        action_notes.append(
            f"Elevator {elev.elevator_id} started MOVING F{elev.current_floor}->F{next_floor} "
            f"(placed on FEL for t={arrival_t:.2f}s)"
        )

    # --------------------------------------------------------------------------
    # Central Dispatcher & Empty Elevator Idle Policy
    # --------------------------------------------------------------------------
    def central_dispatcher(self, floor: int, action_notes: list):
        for elev in self.master_list.values():
            if floor in elev.assigned_calls:
                return

        call_dir = "UP" if floor == 0 else "DOWN"
        for elev in self.master_list.values():
            if elev.status == "MOVING" and elev.list_location == "FEL":
                if (
                    call_dir == "DOWN"
                    and elev.direction == "DOWN"
                    and elev.current_floor > floor
                ):
                    elev.assigned_calls.add(floor)
                    action_notes.append(
                        f"Dispatcher: Moving Elevator {elev.elevator_id} absorbed stop at F{floor}"
                    )
                    return
                if (
                    call_dir == "UP"
                    and elev.direction == "UP"
                    and elev.current_floor < floor
                ):
                    elev.assigned_calls.add(floor)
                    action_notes.append(
                        f"Dispatcher: Moving Elevator {elev.elevator_id} absorbed stop at F{floor}"
                    )
                    return

        idle_elevators = [e for e in self.master_list.values() if e.status == "IDLE"]
        if idle_elevators:
            chosen = min(
                idle_elevators,
                key=lambda e: (abs(e.current_floor - floor), e.elevator_id),
            )
            chosen.assigned_calls.add(floor)
            action_notes.append(
                f"Dispatcher: Pulled IDLE Elevator {chosen.elevator_id} from DEL[{chosen.current_floor}] for F{floor}"
            )
            self.dispatch_next_segment(chosen, self.clock, action_notes)

    def apply_idle_policy(
        self, elev: Elevator, current_time: float, action_notes: list
    ):
        assigned_anywhere = set().union(
            *(e.assigned_calls for e in self.master_list.values())
        )
        pending = [
            f
            for f in range(NUM_FLOORS)
            if self.hall_calls[f] and f not in assigned_anywhere
        ]

        if pending:
            upper_pending = [f for f in pending if f >= 2]
            next_call = max(upper_pending) if upper_pending else 0
            elev.assigned_calls.add(next_call)
            action_notes.append(
                f"Elevator {elev.elevator_id} claimed pending hall call at F{next_call}"
            )
            self.dispatch_next_segment(elev, current_time, action_notes)
        else:
            elev.status = "IDLE"
            elev.direction = "NONE"
            elev.target_floor = None
            self.move_to_del(elev, elev.current_floor)
            action_notes.append(
                f"Elevator {elev.elevator_id} is now IDLE (doors closed) on DEL[{elev.current_floor}]"
            )

    # --------------------------------------------------------------------------
    # Event Handlers
    # --------------------------------------------------------------------------
    def handle_customer_arrival(self, floor: int, action_notes: list):
        guest = Guest(self.next_guest_id, floor, self.clock)
        self.next_guest_id += 1
        self.floor_queues[floor].append(guest)
        self.hall_calls[floor] = True
        action_notes.append(f"{guest} arrived at F{floor} and joined FCFS queue")

        next_t = self.clock + self.sample_interarrival()
        if next_t <= SIM_DURATION:
            next_f = self.sample_origin_floor()
            self.schedule_fel(next_t, "CUSTOMER_ARRIVAL", {"floor": next_f})

        self.central_dispatcher(floor, action_notes)

    def handle_stop_at_floor(
        self, elev: Elevator, floor: int, start_time: float, action_notes: list
    ):
        self.move_to_del(elev, floor)
        service_clock = start_time

        # 1. Alighting at Floor 1 (LIFO)
        if floor == LOBBY_FLOOR and elev.passenger_stack:
            elev.status = "ALIGHTING"
            exited = []
            while elev.passenger_stack:
                guest = elev.passenger_stack.pop()
                service_clock += EXIT_TIME
                t_sys = service_clock - guest.arrival_time
                self.system_times.append(t_sys)
                exited.append(f"{guest} (T_sys={t_sys:.2f}s)")
            action_notes.append(
                f"Elevator {elev.elevator_id} stopped on DEL[1] -> LIFO Exited: {', '.join(exited)}"
            )

        # 2. Boarding at Floor f (FCFS)
        if self.floor_queues[floor]:
            elev.status = "BOARDING"
            boarded = []
            while self.floor_queues[floor]:
                guest = self.floor_queues[floor].popleft()
                service_clock += BOARD_TIME
                elev.passenger_stack.append(guest)
                boarded.append(str(guest))
            self.hall_calls[floor] = False
            action_notes.append(
                f"Elevator {elev.elevator_id} stopped on DEL[{floor}] -> FCFS Boarded: {', '.join(boarded)} "
                f"(done at t={service_clock:.2f}s)"
            )

        elev.assigned_calls.discard(floor)

        # 3. Depart or go IDLE
        if elev.passenger_stack or elev.assigned_calls:
            self.dispatch_next_segment(elev, service_clock, action_notes)
        else:
            self.apply_idle_policy(elev, service_clock, action_notes)

    def handle_elevator_event(self, payload: dict, action_notes: list):
        elev = self.master_list[payload["elevator_id"]]
        next_floor = payload["next_floor"]
        elev.current_floor = next_floor

        if self.needs_stop_at(elev, next_floor):
            self.handle_stop_at_floor(elev, next_floor, self.clock, action_notes)
        else:
            action_notes.append(
                f"Elevator {elev.elevator_id} passed through F{next_floor} without stopping"
            )
            self.dispatch_next_segment(elev, self.clock, action_notes)

    # --------------------------------------------------------------------------
    # Detailed Trace Formatting (Includes Full FEL, DELs, & Named Guests)
    # --------------------------------------------------------------------------
    def format_fel(self) -> str:
        if not self.fel:
            return "  FEL (Future Event List): [EMPTY]"
        sorted_fel = sorted(self.fel, key=lambda x: (x[0], x[1]))
        items = []
        for t, _, etype, payload in sorted_fel:
            if etype == "CUSTOMER_ARRIVAL":
                items.append(f"(t={t:.2f}s, CUSTOMER_ARRIVAL at F{payload['floor']})")
            else:
                items.append(
                    f"(t={t:.2f}s, {etype}: F{payload['from_floor']}->F{payload['next_floor']})"
                )
        return "  FEL (Future Event List): " + " | ".join(items)

    def format_dels(self) -> str:
        active_dels = [
            f"DEL[{f}]: {[f'E{e}' for e in sorted(self.dels[f])]}"
            for f in range(NUM_FLOORS)
            if self.dels[f]
        ]
        return "  DELs (Stationary/Idle):  " + (
            ", ".join(active_dels) if active_dels else "[NONE]"
        )

    def record_trace(self, event_type: str, detail: str, action_notes: list):
        lines = [
            "-" * 90,
            f"Event #{self.event_count:02d} | CLOCK: {self.clock:7.2f} s | {event_type} ({detail})",
        ]
        for note in action_notes:
            lines.append(f"  -> {note}")

        lines.append(self.format_fel())
        lines.append(self.format_dels())

        lines.append("  Elevators (Master List):")
        for k in range(1, self.num_elevators + 1):
            e = self.master_list[k]
            pax_list = [str(g) for g in e.passenger_stack]
            lines.append(
                f"    Elevator {k} | Floor: F{e.current_floor} | Dir: {e.direction:<4} | "
                f"Status: {e.status:<6} | List: {e.list_location:<6} | "
                f"Passengers Inside ({len(pax_list)}): {pax_list}"
            )

        non_empty_qs = [
            f"F{f}: {[str(g) for g in self.floor_queues[f]]}"
            for f in range(NUM_FLOORS)
            if self.floor_queues[f]
        ]
        lines.append(
            "  Floor Waiting Queues (FCFS): "
            + (", ".join(non_empty_qs) if non_empty_qs else "[All Empty]")
        )
        self.trace_lines.append("\n".join(lines))

    def run(self):
        # Seed initial CUSTOMER_ARRIVAL at t = 0.00s
        first_t = self.sample_interarrival()
        first_floor = self.sample_origin_floor()
        if first_t <= SIM_DURATION:
            self.schedule_fel(first_t, "CUSTOMER_ARRIVAL", {"floor": first_floor})

        # Record Event #00 (Initial State at CLOCK = 0.00 s)
        if self.enable_trace:
            init_notes = [
                f"Simulation initialized at t=0.00s. All {self.num_elevators} elevators start IDLE on DEL[{LOBBY_FLOOR}] (Main Lobby).",
                f"Scheduled first CUSTOMER_ARRIVAL at Floor {first_floor} on FEL for t={first_t:.2f}s."
            ]
            self.record_trace("INITIALIZATION", "Simulation Start", init_notes)

        while self.fel:
            event_time, _, event_type, payload = heapq.heappop(self.fel)
            self.clock = event_time
            self.event_count += 1
            action_notes = []

            if event_type == "CUSTOMER_ARRIVAL":
                self.handle_customer_arrival(payload["floor"], action_notes)
                detail = f"Floor {payload['floor']}"
            else:
                self.handle_elevator_event(payload, action_notes)
                detail = f"Arrived Floor {payload['next_floor']}"

            if self.enable_trace and self.event_count <= TRACE_EVENTS:
                self.record_trace(event_type, detail, action_notes)

        mean_t = statistics.mean(self.system_times) if self.system_times else 0.0
        std_t = (
            statistics.stdev(self.system_times) if len(self.system_times) > 1 else 0.0
        )
        return {
            "N": self.num_elevators,
            "served": len(self.system_times),
            "mean_t_sys": mean_t,
            "std_t_sys": std_t,
            "max_t_sys": max(self.system_times) if self.system_times else 0.0,
            "system_times": self.system_times,
        }


if __name__ == "__main__":
    print("=== SIMULATION EVENT TRACE (N = 3, FIRST 30 EVENTS) ===")
    sim_trace = HotelElevatorSimulation(
        num_elevators=3, seed=RANDOM_SEED, enable_trace=True
    )
    sim_trace.run()
    print("\n".join(sim_trace.trace_lines))
