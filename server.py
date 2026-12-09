import argparse
import json
import math
import selectors
import socket
import time


# Configuration
ROWS = 6
COLUMNS = 7
MAX_PLAYERS = 2
MAX_OPEN_CONNECTIONS = 8
BUFFER_SIZE = 4096
MAX_MESSAGE_SIZE = 65536

DEFAULT_GRACE_PERIOD = 60
COUNTDOWN_INTERVAL = 10
HEARTBEAT_INTERVAL = 5
HEARTBEAT_TIMEOUT = 30
UNREGISTERED_TIMEOUT = 120
SELECT_TIMEOUT = 1.0

ROLES = ("PLAYER_1", "PLAYER_2")
CONNECTED = "CONNECTED"
TEMPORARILY_DISCONNECTED = "TEMPORARILY_DISCONNECTED"

selector = selectors.DefaultSelector()
clients = {}


class GameSession:
    """Store the current game and player sessions."""

    def __init__(self):
        self.grace_period = DEFAULT_GRACE_PERIOD
        self.players = {}
        self.fsm_state = "INIT"
        self.reset_match()

    def reset_match(self):
        """Reset scores and round information."""
        self.scores = {"PLAYER_1": 0, "PLAYER_2": 0, "DRAWS": 0}
        self.round_number = 0
        self.starting_player = "PLAYER_1"
        self.reset_round()

    def reset_round(self):
        """Reset the board and round flags."""
        self.board = [[0 for _ in range(COLUMNS)] for _ in range(ROWS)]
        self.active_player = None
        self.game_started = False
        self.game_over = False
        self.paused = False


game = GameSession()


# Helpers

def log(text):
    """Print a timestamped log message."""
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


def set_state(state):
    """Update the game state."""
    game.fsm_state = state
    log(f"FSM State: {state}")


def opponent_role(role):
    """Return the opposing player role."""
    return "PLAYER_2" if role == "PLAYER_1" else "PLAYER_1"


def player_name(role):
    """Return a player's name."""
    record = game.players.get(role)
    return record["player_id"] if record else None


def is_connected(role):
    """Check whether a player is connected."""
    record = game.players.get(role)
    return bool(record) and record["status"] == CONNECTED


def players_payload():
    """Return player names by role."""
    return {role: player_name(role) for role in ROLES}


def snapshot():
    """Return the current game state."""
    return {
        "board": [row[:] for row in game.board],
        "active_player": game.active_player,
        "scores": dict(game.scores),
        "players": players_payload(),
        "round": game.round_number,
        "paused": game.paused
    }


def ranged_int(low, high, label):
    """Create an integer argument validator."""

    def check(value):
        try:
            number = int(value)
        except ValueError:
            raise argparse.ArgumentTypeError(
                f"{label} must be a number."
            )

        if not low <= number <= high:
            raise argparse.ArgumentTypeError(
                f"{label} must be between {low} and {high}."
            )

        return number

    return check


def parse_arguments():
    """Parse server arguments."""
    parser = argparse.ArgumentParser(
        description="Connect Four Multiplayer Game Server"
    )

    parser.add_argument(
        "-p", "--port",
        type=ranged_int(1024, 65535, "Port"),
        required=True,
        help="Listening port (1024-65535)"
    )

    parser.add_argument(
        "-g", "--grace-period",
        type=ranged_int(10, 600, "Grace period"),
        default=DEFAULT_GRACE_PERIOD,
        help="Reconnect timeout in seconds (default 60)"
    )

    return parser.parse_args()


# Socket communication

def send_message(conn, message):
    """Queue a JSON message for transmission."""
    state = clients.get(conn)

    if state is None:
        return

    state["out_buffer"].extend(
        json.dumps(message).encode("utf-8") + b"\n"
    )

    try:
        selector.modify(
            conn,
            selectors.EVENT_READ | selectors.EVENT_WRITE,
            data=state
        )
    except (KeyError, ValueError, OSError) as error:
        handle_connection_lost(conn, type(error).__name__)


def send_to_role(role, message):
    """Send a message to a connected player."""
    record = game.players.get(role)

    if record and record["status"] == CONNECTED and record["conn"]:
        send_message(record["conn"], message)


def broadcast(message):
    """Send a message to both players."""
    for role in ROLES:
        send_to_role(role, message)


def send_error(conn, error, detail=None):
    """Send an error response."""
    message = {"message": "ERROR", "error": error}

    if detail:
        message["detail"] = detail

    send_message(conn, message)


def reject(conn, error, detail=None):
    """Send an error before closing a connection."""
    send_error(conn, error, detail)

    if conn in clients:
        clients[conn]["close_after_send"] = True


def send_state_update():
    """Broadcast the current board and scores."""
    broadcast({"message": "STATE_UPDATE", **snapshot()})


def close_socket(conn):
    """Unregister and close a connection."""
    try:
        selector.unregister(conn)
    except (KeyError, ValueError):
        pass

    try:
        conn.close()
    except OSError:
        pass

    clients.pop(conn, None)


# Session management

def remove_player(role, farewell=None):
    """Remove a player from the session."""
    record = game.players.pop(role, None)

    if record is None:
        return

    conn = record["conn"]

    if conn is not None and conn in clients:
        clients[conn]["role"] = None

        if farewell:
            send_message(conn, farewell)

            if conn in clients:
                clients[conn]["close_after_send"] = True
        else:
            close_socket(conn)


def cleanup_session():
    """Reset the session when no players remain."""
    for role in list(game.players):
        remove_player(role)

    set_state("CLEANUP")
    game.reset_match()
    set_state("INIT")
    log("Game session cleaned up. Waiting for players.")


def return_to_lobby(remaining_role, note):
    """Move the remaining player into a new lobby."""
    record = game.players.get(remaining_role)

    if record is None or record["status"] != CONNECTED:
        cleanup_session()
        return

    game.players.clear()
    game.players["PLAYER_1"] = record
    clients[record["conn"]]["role"] = "PLAYER_1"

    game.reset_match()
    set_state("WAITING_FOR_PLAYERS")

    log(f"{record['player_id']} returned to the lobby as PLAYER_1.")

    send_message(record["conn"], {
        "message": "LOBBY_WAIT",
        "player_id": record["player_id"],
        "note": note
    })


# Game logic

def check_win(player_number):
    """Check for four consecutive discs."""
    directions = [(0, 1), (1, 0), (1, 1), (1, -1)]

    for row in range(ROWS):
        for column in range(COLUMNS):
            if game.board[row][column] != player_number:
                continue

            for row_change, column_change in directions:
                count = 0

                for step in range(4):
                    new_row = row + step * row_change
                    new_column = column + step * column_change

                    if (
                        0 <= new_row < ROWS
                        and 0 <= new_column < COLUMNS
                        and game.board[new_row][new_column] == player_number
                    ):
                        count += 1
                    else:
                        break

                if count == 4:
                    return True

    return False


def check_draw():
    """Check whether the board is full."""
    return all(game.board[0][column] != 0 for column in range(COLUMNS))


def start_round():
    """Start a new round and alternate the starting player."""
    if not all(is_connected(role) for role in ROLES):
        return

    game.round_number += 1
    game.starting_player = ROLES[(game.round_number - 1) % 2]
    game.reset_round()
    game.active_player = game.starting_player
    game.game_started = True

    for record in game.players.values():
        record["play_again"] = None

    set_state("GAME_START")

    for role in ROLES:
        send_to_role(role, {
            "message": "GAME_START",
            "player_id": player_name(role),
            "role": role,
            "opponent_id": player_name(opponent_role(role)),
            "starting_player": game.starting_player,
            "round": game.round_number,
            "scores": dict(game.scores),
            "grace_period": game.grace_period
        })

    log(
        f"Round {game.round_number}: "
        f"{player_name('PLAYER_1')} (X) vs "
        f"{player_name('PLAYER_2')} (O). "
        f"{player_name(game.starting_player)} moves first."
    )

    set_state("PLAYER_TURN")
    send_state_update()


def process_move(conn, message):
    """Validate and apply a player's move."""
    role = clients[conn]["role"]

    if not game.game_started or game.game_over:
        send_error(conn, "GAME_NOT_ACTIVE")
        return

    if game.paused:
        send_error(conn, "GAME_PAUSED", "Waiting for a player to reconnect.")
        return

    if role != game.active_player:
        send_error(conn, "OUT_OF_TURN")
        return

    column = message.get("column")

    if (
        not isinstance(column, int)
        or isinstance(column, bool)
        or not 0 <= column < COLUMNS
    ):
        send_error(conn, "INVALID_COLUMN")
        return

    set_state("EVALUATE_MOVE")
    player_number = 1 if role == "PLAYER_1" else 2

    for row in range(ROWS - 1, -1, -1):
        if game.board[row][column] == 0:
            game.board[row][column] = player_number
            break
    else:
        send_error(conn, "COLUMN_FULL")
        set_state("PLAYER_TURN")
        return

    log(f"{player_name(role)} placed a disc in column {column + 1}.")
    set_state("CHECK_WIN_DRAW")

    if check_win(player_number):
        game.scores[role] += 1
        end_round("WIN", role)
        return

    if check_draw():
        game.scores["DRAWS"] += 1
        end_round("DRAW")
        return

    game.active_player = opponent_role(role)
    set_state("PLAYER_TURN")
    send_state_update()


def end_round(result, winner_role=None):
    """Finish a round and request rematch decisions."""
    game.game_over = True
    game.active_player = None
    game.paused = False

    set_state("GAME_OVER")
    log(f"Game result: {result}")

    if winner_role:
        log(f"Winner: {player_name(winner_role)}")

    log(f"Scores: {game.scores}")

    send_state_update()

    broadcast({
        "message": "GAME_OVER",
        "result": result,
        "winner": player_name(winner_role) if winner_role else None,
        "scores": dict(game.scores),
        "players": players_payload()
    })

    set_state("PLAY_AGAIN")

    for record in game.players.values():
        record["play_again"] = None

    broadcast({
        "message": "PLAY_AGAIN_PROMPT",
        "question": "Do you want to play again? (Y/N)"
    })


def forfeit(leaving_role, reason):
    """End a game when a player forfeits."""
    winner_role = opponent_role(leaving_role)
    leaver = player_name(leaving_role)
    winner = player_name(winner_role)

    game.game_over = True
    game.active_player = None
    game.paused = False

    if winner:
        game.scores[winner_role] += 1

    players = players_payload()

    set_state("GAME_OVER")
    log(f"{leaver} forfeited ({reason}). Winner: {winner}")

    remove_player(leaving_role)

    send_to_role(winner_role, {
        "message": "GAME_OVER",
        "result": "FORFEIT",
        "reason": reason,
        "winner": winner,
        "loser": leaver,
        "scores": dict(game.scores),
        "players": players
    })

    return_to_lobby(
        winner_role,
        f"{leaver} left the match. Waiting for a new opponent..."
    )


def leave_after_game(role, reason, farewell=True):
    """Handle a player leaving after a round."""
    name = player_name(role)
    other = opponent_role(role)

    log(f"{name} left after the game ({reason}).")

    remove_player(
        role,
        {"message": "GOODBYE", "player_id": name} if farewell else None
    )

    send_to_role(other, {
        "message": "OPPONENT_LEFT",
        "player_id": name,
        "reason": reason
    })

    return_to_lobby(other, f"{name} left. Waiting for a new opponent...")


# Disconnect and reconnect

def handle_connection_lost(conn, reason):
    """Handle an unexpected connection failure."""
    state = clients.get(conn)

    if state is None:
        return

    role = state["role"]
    player_id = state["player_id"]

    close_socket(conn)
    log(f"Connection lost: {player_id or 'unregistered client'} ({reason}).")

    record = game.players.get(role) if role else None

    if record is None or record["conn"] is not conn:
        return

    if game.game_started and not game.game_over:
        mark_temporarily_disconnected(role)

    elif game.game_started and game.game_over:
        leave_after_game(role, "DISCONNECTED", farewell=False)

    else:
        log(f"{player_id} left the lobby.")
        remove_player(role)
        cleanup_session()


def mark_temporarily_disconnected(role):
    """Preserve the game and start the reconnect timer."""
    record = game.players[role]
    now = time.monotonic()

    record["conn"] = None
    record["status"] = TEMPORARILY_DISCONNECTED
    record["disconnected_at"] = now
    record["deadline"] = now + game.grace_period
    record["next_countdown"] = now + COUNTDOWN_INTERVAL

    game.paused = True
    set_state("WAITING_FOR_RECONNECT")

    discs = sum(cell != 0 for row in game.board for cell in row)

    log(
        f"{record['player_id']} disconnected. "
        f"Preserving game for {game.grace_period}s."
    )
    log(
        f"Preserved state: round {game.round_number}, "
        f"turn {game.active_player}, discs {discs}, "
        f"scores {game.scores}"
    )

    send_to_role(opponent_role(role), {
        "message": "PLAYER_DISCONNECTED",
        "player_id": record["player_id"],
        "grace_period": game.grace_period,
        "seconds_remaining": game.grace_period
    })


def reattach_player(conn, role):
    """Reconnect a player to their existing session."""
    record = game.players[role]
    downtime = time.monotonic() - record["disconnected_at"]

    record["conn"] = conn
    record["status"] = CONNECTED
    record["deadline"] = None
    record["next_countdown"] = None

    clients[conn]["player_id"] = record["player_id"]
    clients[conn]["role"] = role

    other = opponent_role(role)

    log(
        f"{record['player_id']} reconnected as {role} "
        f"after {downtime:.1f}s."
    )

    if is_connected(other):
        game.paused = False
        set_state("PLAYER_TURN")

    send_to_role(other, {
        "message": "PLAYER_RECONNECTED",
        "player_id": record["player_id"]
    })

    for each_role in ROLES:
        send_to_role(each_role, {
            "message": "STATE_RESUME",
            "player_id": player_name(each_role),
            "role": each_role,
            "opponent_id": player_name(opponent_role(each_role)),
            "reconnected_player": record["player_id"],
            "grace_period": game.grace_period,
            **snapshot()
        })

    log(
        f"STATE_RESUME sent. Active turn: {game.active_player}, "
        f"scores: {game.scores}"
    )

    other_record = game.players.get(other)

    if (
        other_record
        and other_record["status"] == TEMPORARILY_DISCONNECTED
    ):
        remaining = max(
            0, other_record["deadline"] - time.monotonic()
        )

        send_to_role(role, {
            "message": "PLAYER_DISCONNECTED",
            "player_id": other_record["player_id"],
            "grace_period": game.grace_period,
            "seconds_remaining": math.ceil(remaining)
        })


# Incoming messages

def handle_connect(conn, message):
    """Register a new player or reconnect an existing one."""
    state = clients[conn]

    if state["role"] is not None:
        send_error(conn, "ALREADY_CONNECTED")
        return

    player_id = message.get("player_id")

    if (
        not isinstance(player_id, str)
        or not player_id.strip()
        or len(player_id.strip()) > 32
    ):
        reject(conn, "INVALID_PLAYER_ID")
        return

    player_id = player_id.strip()

    for role, record in game.players.items():
        if record["player_id"] == player_id:
            if record["status"] == TEMPORARILY_DISCONNECTED:
                reattach_player(conn, role)
            else:
                reject(
                    conn,
                    "DUPLICATE_PLAYER_ID",
                    "That name is already playing."
                )
            return

    if game.game_started or len(game.players) >= MAX_PLAYERS:
        reject(conn, "LOBBY_FULL")
        return

    role = "PLAYER_1" if "PLAYER_1" not in game.players else "PLAYER_2"

    game.players[role] = {
        "player_id": player_id,
        "conn": conn,
        "status": CONNECTED,
        "disconnected_at": None,
        "deadline": None,
        "next_countdown": None,
        "play_again": None
    }

    state["player_id"] = player_id
    state["role"] = role

    log(f"{player_id} connected as {role}.")

    if role == "PLAYER_1":
        set_state("WAITING_FOR_PLAYERS")

        send_message(conn, {
            "message": "LOBBY_WAIT",
            "player_id": player_id
        })

        log("Waiting for Player 2...")
    else:
        start_round()


def handle_play_again(conn, message):
    """Record a player's rematch decision."""
    role = clients[conn]["role"]

    if game.fsm_state != "PLAY_AGAIN":
        send_error(conn, "NO_PLAY_AGAIN_PENDING")
        return

    answer = message.get("answer")

    if not isinstance(answer, bool):
        send_error(conn, "INVALID_ANSWER")
        return

    if not answer:
        leave_after_game(role, "DECLINED_REMATCH")
        return

    game.players[role]["play_again"] = True
    log(f"{player_name(role)} wants a rematch.")

    if all(
        game.players.get(each, {}).get("play_again") for each in ROLES
    ):
        start_round()
        return

    send_to_role(role, {
        "message": "PLAY_AGAIN_STATUS",
        "status": "WAITING_FOR_OPPONENT",
        "player_id": player_name(opponent_role(role))
    })

    send_to_role(opponent_role(role), {
        "message": "PLAY_AGAIN_STATUS",
        "status": "OPPONENT_READY",
        "player_id": player_name(role)
    })


def handle_quit(conn, message):
    """Handle an intentional player disconnect."""
    state = clients[conn]
    role = state["role"]

    if role is None:
        close_socket(conn)
        return

    if message.get("player_id") != state["player_id"]:
        send_error(conn, "PLAYER_ID_MISMATCH")
        return

    log(f"{state['player_id']} sent DISCONNECT.")

    if game.game_started and not game.game_over:
        forfeit(role, "PLAYER_QUIT")

    elif game.game_started and game.game_over:
        leave_after_game(role, "PLAYER_QUIT", farewell=False)

    else:
        remove_player(role)
        cleanup_session()

    close_socket(conn)


def handle_message(conn, message):
    """Dispatch an incoming protocol message."""
    message_type = message.get("message")
    state = clients[conn]

    if message_type == "CONNECT":
        handle_connect(conn, message)

    elif message_type == "HEARTBEAT_ACK":
        pass

    elif message_type == "DISCONNECT":
        handle_quit(conn, message)

    elif message_type in ("MOVE", "PLAY_AGAIN"):
        if state["role"] is None:
            send_error(conn, "NOT_CONNECTED")

        elif message.get("player_id") != state["player_id"]:
            send_error(conn, "PLAYER_ID_MISMATCH")

        elif message_type == "MOVE":
            process_move(conn, message)

        else:
            handle_play_again(conn, message)

    else:
        send_error(conn, "UNKNOWN_MESSAGE")


# Selector callbacks

def accept_connections(server_socket):
    """Accept incoming TCP connections."""
    while True:
        try:
            conn, address = server_socket.accept()
        except (BlockingIOError, OSError):
            break

        if len(clients) >= MAX_OPEN_CONNECTIONS:
            conn.close()
            log(f"Rejected extra connection from {address}.")
            continue

        conn.setblocking(False)
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        now = time.monotonic()

        state = {
            "address": address,
            "in_buffer": bytearray(),
            "out_buffer": bytearray(),
            "player_id": None,
            "role": None,
            "last_seen": now,
            "last_ping": now,
            "close_after_send": False
        }

        clients[conn] = state
        selector.register(conn, selectors.EVENT_READ, data=state)

        log(f"New connection from {address}.")


def read_client(conn):
    """Read and process complete JSON messages."""
    try:
        data = conn.recv(BUFFER_SIZE)

    except BlockingIOError:
        return

    except ConnectionResetError:
        handle_connection_lost(conn, "ConnectionResetError")
        return

    except OSError as error:
        handle_connection_lost(conn, type(error).__name__)
        return

    if not data:
        handle_connection_lost(conn, "connection closed by peer (EOF)")
        return

    state = clients[conn]
    state["last_seen"] = time.monotonic()
    state["in_buffer"].extend(data)

    if len(state["in_buffer"]) > MAX_MESSAGE_SIZE:
        send_error(conn, "MESSAGE_TOO_LARGE")
        handle_connection_lost(conn, "message too large")
        return

    while b"\n" in state["in_buffer"]:
        line, _, remaining = state["in_buffer"].partition(b"\n")
        state["in_buffer"] = bytearray(remaining)

        if not line.strip():
            continue

        try:
            message = json.loads(line.decode("utf-8"))

        except (UnicodeDecodeError, json.JSONDecodeError):
            send_error(conn, "INVALID_JSON")
            continue

        if not isinstance(message, dict):
            send_error(conn, "INVALID_MESSAGE")
            continue

        handle_message(conn, message)

        if conn not in clients:
            return


def write_client(conn):
    """Send queued data without blocking."""
    state = clients.get(conn)

    if state is None:
        return

    out_buffer = state["out_buffer"]

    try:
        sent = conn.send(out_buffer)

    except BlockingIOError:
        return

    except (BrokenPipeError, ConnectionResetError) as error:
        handle_connection_lost(conn, type(error).__name__)
        return

    except OSError as error:
        handle_connection_lost(conn, type(error).__name__)
        return

    if sent == 0:
        handle_connection_lost(conn, "send returned 0")
        return

    del out_buffer[:sent]

    if out_buffer:
        return

    if state["close_after_send"]:
        close_socket(conn)
        return

    try:
        selector.modify(conn, selectors.EVENT_READ, data=state)

    except (KeyError, ValueError, OSError) as error:
        handle_connection_lost(conn, type(error).__name__)


def check_timers():
    """Check reconnect deadlines and send heartbeats."""
    now = time.monotonic()

    for role in ROLES:
        record = game.players.get(role)

        if (
            record is None
            or record["status"] != TEMPORARILY_DISCONNECTED
        ):
            continue

        remaining = record["deadline"] - now

        if remaining <= 0:
            log(f"Grace period expired for {record['player_id']}.")
            forfeit(role, "RECONNECT_TIMEOUT")
            return

        if now >= record["next_countdown"]:
            record["next_countdown"] += COUNTDOWN_INTERVAL
            seconds = math.ceil(remaining)

            log(
                f"Waiting for {record['player_id']}: "
                f"{seconds}s remaining."
            )

            send_to_role(opponent_role(role), {
                "message": "RECONNECT_COUNTDOWN",
                "player_id": record["player_id"],
                "seconds_remaining": seconds
            })

    for conn, state in list(clients.items()):
        if conn not in clients:
            continue

        idle = now - state["last_seen"]

        if state["role"] is None:
            if idle > UNREGISTERED_TIMEOUT and not state["close_after_send"]:
                log(f"Closing idle connection {state['address']}.")
                close_socket(conn)
            continue

        if idle > HEARTBEAT_TIMEOUT:
            handle_connection_lost(
                conn,
                f"heartbeat timeout ({HEARTBEAT_TIMEOUT}s without data)"
            )
            continue

        if now - state["last_ping"] >= HEARTBEAT_INTERVAL:
            state["last_ping"] = now
            send_message(conn, {"message": "HEARTBEAT"})


# Server startup

def start_server(port, grace_period):
    """Start the TCP server and selector loop."""
    game.grace_period = grace_period

    server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_socket.setsockopt(
        socket.SOL_SOCKET, socket.SO_REUSEADDR, 1
    )

    try:
        server_socket.bind(("0.0.0.0", port))
        server_socket.listen()
        server_socket.setblocking(False)

        selector.register(
            server_socket, selectors.EVENT_READ, data=None
        )

        print("Connect Four Server Started")
        print("----------------------------")
        print("Host: 0.0.0.0")
        print(f"Port: {port}")
        print(f"Reconnect grace period: {grace_period}s")

        log(f"FSM State: {game.fsm_state}")
        log("Waiting for players...")

        while True:
            events = selector.select(timeout=SELECT_TIMEOUT)

            for key, mask in events:
                if key.data is None:
                    accept_connections(key.fileobj)
                    continue

                conn = key.fileobj

                if conn not in clients:
                    continue

                if mask & selectors.EVENT_READ:
                    read_client(conn)

                if conn in clients and mask & selectors.EVENT_WRITE:
                    write_client(conn)

            check_timers()

    except KeyboardInterrupt:
        print("\nShutting down server...")

    except OSError as error:
        print(f"[ERROR] Server socket error: {error}")

    finally:
        for conn in list(clients):
            close_socket(conn)

        try:
            selector.unregister(server_socket)
        except (KeyError, ValueError):
            pass

        server_socket.close()
        selector.close()

        print("Server stopped.")


def main():
    """Run the server."""
    args = parse_arguments()
    start_server(args.port, args.grace_period)


if __name__ == "__main__":
    main()
