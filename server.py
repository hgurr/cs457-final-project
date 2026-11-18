import argparse
import json
import selectors
import socket


# Game configuration
ROWS = 6
COLUMNS = 7
MAX_PLAYERS = 2
BUFFER_SIZE = 4096
MAX_MESSAGE_SIZE = 65536

# Server and game state
selector = selectors.DefaultSelector()
clients = {}
players = {}

board = [[0 for _ in range(COLUMNS)] for _ in range(ROWS)]
active_player = "PLAYER_1"

game_started = False
game_over = False
fsm_state = "INIT"


# Check that the server port is valid.
def valid_port(value):
    """Validate that the port is within the allowed range."""
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Port must be a number.")

    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError(
            "Port must be between 1024 and 65535."
        )

    return port


# Get the port number from the command line.
def parse_arguments():
    """Parse server command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Connect Four Multiplayer Game Server"
    )

    parser.add_argument(
        "-p",
        "--port",
        type=valid_port,
        required=True,
        help="Listening port (1024-65535)"
    )

    return parser.parse_args()


# Add a message to the client's outgoing data.
def send_message(conn, message):
    """Serialize a message and queue it for TCP transmission."""
    if conn not in clients:
        return

    data = json.dumps(message).encode("utf-8") + b"\n"
    state = clients[conn]
    state["out_buffer"].extend(data)

    try:
        selector.modify(
            conn,
            selectors.EVENT_READ | selectors.EVENT_WRITE,
            data=state
        )
    except (KeyError, ValueError, OSError):
        disconnect_client(conn)


# Send the same message to all players.
def broadcast(message):
    """Send a message to both connected players."""
    for conn in list(players.values()):
        send_message(conn, message)


# Send an error message to one client.
def send_error(conn, error):
    """Send an ERROR message to a client."""
    send_message(conn, {
        "message": "ERROR",
        "error": error
    })


# Share the current board and whose turn it is.
def send_state_update():
    """Broadcast the current board and active player."""
    broadcast({
        "message": "STATE_UPDATE",
        "board": [row[:] for row in board],
        "active_player": active_player
    })


# Clear the board for a new game.
def reset_board():
    """Create a new empty game board."""
    global board
    board = [[0 for _ in range(COLUMNS)] for _ in range(ROWS)]


# Check whether a player has four discs in a row.
def check_win(player_number):
    """Check for four consecutive discs in any direction."""
    directions = [
        (0, 1),    # Horizontal
        (1, 0),    # Vertical
        (1, 1),    # Diagonal down-right
        (1, -1)    # Diagonal down-left
    ]

    for row in range(ROWS):
        for column in range(COLUMNS):
            if board[row][column] != player_number:
                continue

            for row_change, column_change in directions:
                count = 0

                for step in range(4):
                    new_row = row + step * row_change
                    new_column = column + step * column_change

                    if (
                        0 <= new_row < ROWS
                        and 0 <= new_column < COLUMNS
                        and board[new_row][new_column] == player_number
                    ):
                        count += 1
                    else:
                        break

                if count == 4:
                    return True

    return False


# Check whether the board is full.
def check_draw():
    """Check whether every column is full."""
    return all(board[0][column] != 0 for column in range(COLUMNS))


# End the game and send the result to both players.
def end_game(result, winner=None):
    """Transition to GAME_OVER and notify both players."""
    global game_over, active_player, fsm_state

    if game_over:
        return

    game_over = True
    active_player = None
    fsm_state = "GAME_OVER"

    print(f"FSM State: {fsm_state}")
    print(f"Game result: {result}")

    if winner:
        print(f"Winner: {winner}")

    # Send the final board without requesting another move.
    send_state_update()

    broadcast({
        "message": "GAME_OVER",
        "result": result,
        "winner": winner
    })


# Set up the players and begin the game.
def start_game():
    """Assign player roles and start the game."""
    global game_started, game_over, active_player, fsm_state

    if len(players) != MAX_PLAYERS:
        return

    fsm_state = "GAME_START"
    game_started = True
    game_over = False
    active_player = "PLAYER_1"
    reset_board()

    print(f"FSM State: {fsm_state}")

    player_one_conn = players["PLAYER_1"]
    player_two_conn = players["PLAYER_2"]

    player_one = clients[player_one_conn]
    player_two = clients[player_two_conn]

    send_message(player_one_conn, {
        "message": "GAME_START",
        "player_id": player_one["player_id"],
        "role": "PLAYER_1",
        "opponent_id": player_two["player_id"],
        "starting_player": "PLAYER_1"
    })

    send_message(player_two_conn, {
        "message": "GAME_START",
        "player_id": player_two["player_id"],
        "role": "PLAYER_2",
        "opponent_id": player_one["player_id"],
        "starting_player": "PLAYER_1"
    })

    fsm_state = "PLAYER_TURN"

    print("Both players connected.")
    print(f"FSM State: {fsm_state}")
    print("Game started!")

    send_state_update()


# Check a move, update the board, and switch turns.
def process_move(conn, message):
    """Validate and process a player's move."""
    global active_player, fsm_state

    player = clients[conn]
    role = player["role"]

    if not game_started or game_over:
        send_error(conn, "GAME_NOT_ACTIVE")
        return

    if role != active_player:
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

    fsm_state = "EVALUATE_MOVE"
    print(f"FSM State: {fsm_state}")

    if role == "PLAYER_1":
        player_number = 1
    else:
        player_number = 2

    # Place the disc in the lowest available row.
    for row in range(ROWS - 1, -1, -1):
        if board[row][column] == 0:
            board[row][column] = player_number
            break
    else:
        send_error(conn, "COLUMN_FULL")
        fsm_state = "PLAYER_TURN"
        return

    print(
        f"{player['player_id']} placed a disc "
        f"in column {column + 1}."
    )

    fsm_state = "CHECK_WIN_DRAW"
    print(f"FSM State: {fsm_state}")

    if check_win(player_number):
        end_game("WIN", player["player_id"])
        return

    if check_draw():
        end_game("DRAW")
        return

    # Switch turns only after a valid move.
    active_player = (
        "PLAYER_2" if active_player == "PLAYER_1"
                else "PLAYER_1"
    )

    fsm_state = "PLAYER_TURN"
    print(f"FSM State: {fsm_state}")

    send_state_update()


# Add a player to the lobby.
def handle_connect(conn, message):
    """Register a player and manage the lobby."""
    global fsm_state

    if clients[conn]["role"] is not None:
        send_error(conn, "ALREADY_CONNECTED")
        return

    if game_started or game_over:
        send_error(conn, "LOBBY_FULL")
        return

    player_id = message.get("player_id")

    if (
        not isinstance(player_id, str)
        or not player_id.strip()
        or len(player_id.strip()) > 32
    ):
        send_error(conn, "INVALID_PLAYER_ID")
        return

    player_id = player_id.strip()

    if any(
        clients[player_conn]["player_id"] == player_id
        for player_conn in players.values()
    ):
        send_error(conn, "DUPLICATE_PLAYER_ID")
        return

    if len(players) >= MAX_PLAYERS:
        send_error(conn, "LOBBY_FULL")
        return

    if "PLAYER_1" not in players:
        role = "PLAYER_1"
    else:
        role = "PLAYER_2"

    clients[conn]["player_id"] = player_id
    clients[conn]["role"] = role
    players[role] = conn

    print(f"{player_id} connected as {role}.")

    if role == "PLAYER_1":
        fsm_state = "WAITING_FOR_PLAYERS"

        send_message(conn, {
            "message": "LOBBY_WAIT",
            "player_id": player_id
        })

        print(f"FSM State: {fsm_state}")
        print("Waiting for Player 2...")
    else:
        start_game()


# Choose what to do based on the message received.
def handle_message(conn, message):
    """Process an incoming application protocol message."""
    message_type = message.get("message")

    if message_type == "CONNECT":
        handle_connect(conn, message)

    elif message_type == "MOVE":
        if clients[conn]["role"] is None:
            send_error(conn, "NOT_CONNECTED")
        elif message.get("player_id") != clients[conn]["player_id"]:
            send_error(conn, "PLAYER_ID_MISMATCH")
        else:
            process_move(conn, message)

    elif message_type == "DISCONNECT":
        player_id = message.get("player_id")

        if (
            clients[conn]["role"] is not None
            and player_id != clients[conn]["player_id"]
        ):
            send_error(conn, "PLAYER_ID_MISMATCH")
        else:
            disconnect_client(conn)

    else:
        send_error(conn, "UNKNOWN_MESSAGE")


# Reset the game after all clients leave.
def reset_session_if_empty():
    """Clean up the game after both clients disconnect."""
    global game_started, game_over, active_player, fsm_state

    if clients or players:
        return

    fsm_state = "CLEANUP"
    print(f"FSM State: {fsm_state}")

    reset_board()

    game_started = False
    game_over = False
    active_player = "PLAYER_1"

    fsm_state = "INIT"
    print("Game session cleaned up.")
    print(f"FSM State: {fsm_state}")
    print("Waiting for a new game.")


# Remove a client and handle a player leaving mid-game.
def disconnect_client(conn):
    """Remove a client and handle a forfeit when necessary."""
    global game_over, active_player, fsm_state

    if conn not in clients:
        return

    player = clients[conn]
    role = player["role"]
    player_id = player["player_id"]

    # An active game ends if a player disconnects.
    if (
        game_started
        and not game_over
        and role in players
    ):
        opponent_role = (
            "PLAYER_2" if role == "PLAYER_1"
            else "PLAYER_1"
        )

        opponent_conn = players.get(opponent_role)

        game_over = True
        active_player = None
        fsm_state = "GAME_OVER"

        if opponent_conn in clients:
            opponent_id = clients[opponent_conn]["player_id"]

            send_message(opponent_conn, {
                "message": "GAME_OVER",
                "result": "FORFEIT",
                "winner": opponent_id
            })

            print(f"{player_id} disconnected.")
            print(f"{opponent_id} wins by forfeit.")

    if role in players and players[role] == conn:
        del players[role]

    try:
        selector.unregister(conn)
    except (KeyError, ValueError):
        pass

    try:
        conn.close()
    except OSError:
        pass

    clients.pop(conn, None)

    print(f"Disconnected: {player_id or 'Unregistered client'}")

    # If the first player leaves before a game starts,
    # return to INIT or keep waiting for another player.
    if not game_started and not players:
        fsm_state = "INIT"

    reset_session_if_empty()


# Accept new players who connect to the server.
def accept_connections(server_socket):
    """Accept incoming TCP connections without blocking."""
    while True:
        try:
            conn, address = server_socket.accept()
        except BlockingIOError:
            break
        except OSError:
            break

        if (
            game_started
            or game_over
            or len(players) >= MAX_PLAYERS
        ):
            conn.close()
            print(f"Rejected extra connection from {address}.")
            continue

        conn.setblocking(False)

        state = {
            "in_buffer": bytearray(),
            "out_buffer": bytearray(),
            "player_id": None,
            "role": None
        }

        clients[conn] = state

        selector.register(
            conn,
            selectors.EVENT_READ,
            data=state
        )

        print(f"New connection from {address}.")


# Read and process messages sent by a client.
def read_client(conn):
    """Read incoming bytes and extract complete JSON messages."""
    try:
        data = conn.recv(BUFFER_SIZE)
    except BlockingIOError:
        return
    except OSError:
        disconnect_client(conn)
        return

    if not data:
        disconnect_client(conn)
        return

    state = clients[conn]
    state["in_buffer"].extend(data)

    if len(state["in_buffer"]) > MAX_MESSAGE_SIZE:
        send_error(conn, "MESSAGE_TOO_LARGE")
        disconnect_client(conn)
        return

    # Process every complete newline-delimited message.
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


# Send any messages waiting to be sent to a client.
def write_client(conn):
    """Send queued data while supporting partial TCP writes."""
    if conn not in clients:
        return

    state = clients[conn]
    out_buffer = state["out_buffer"]

    try:
        sent = conn.send(out_buffer)
    except BlockingIOError:
        return
    except OSError:
        disconnect_client(conn)
        return

    if sent == 0:
        disconnect_client(conn)
        return

    del out_buffer[:sent]

    if not out_buffer and conn in clients:
        try:
            selector.modify(
                conn,
                selectors.EVENT_READ,
                data=state
            )
        except (KeyError, ValueError, OSError):
            disconnect_client(conn)


# Set up the server and keep it running.
def start_server(port):
    """Create the TCP server and run the selector event loop."""
    server_socket = socket.socket(
        socket.AF_INET,
        socket.SOCK_STREAM
    )

    server_socket.setsockopt(
        socket.SOL_SOCKET,
        socket.SO_REUSEADDR,
        1
    )

    try:
        server_socket.bind(("0.0.0.0", port))
        server_socket.listen()
        server_socket.setblocking(False)

        selector.register(
            server_socket,
            selectors.EVENT_READ,
            data=None
        )

        print("Connect Four Server Started")
        print("----------------------------")
        print("Host: 0.0.0.0")
        print(f"Port: {port}")
        print(f"FSM State: {fsm_state}")
        print("Waiting for players...")

        while True:
            events = selector.select()

            for key, mask in events:
                if key.data is None:
                    accept_connections(key.fileobj)
                    continue

                conn = key.fileobj

                if conn not in clients:
                    continue

                if mask & selectors.EVENT_READ:
                    read_client(conn)

                if (
                    conn in clients
                    and mask & selectors.EVENT_WRITE
                ):
                    write_client(conn)

    except KeyboardInterrupt:
        print("\nShutting down server...")

    except OSError as error:
        print(f"[ERROR] Server socket error: {error}")

    finally:
        for conn in list(clients):
            disconnect_client(conn)

        try:
            selector.unregister(server_socket)
        except (KeyError, ValueError):
            pass

        server_socket.close()
        selector.close()

        print("Server stopped.")


# Start the server using the selected port.
def main():
    """Start the server application."""
    args = parse_arguments()
    start_server(args.port)


if __name__ == "__main__":
    main()
