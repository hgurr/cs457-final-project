import argparse
import json
import socket
import sys


# Client configuration
ROWS = 6
COLUMNS = 7
BUFFER_SIZE = 4096
MAX_MESSAGE_SIZE = 65536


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


# Get the server hostname and port from the command line.
def parse_arguments():
    """Parse client command-line arguments."""
    parser = argparse.ArgumentParser(
        description="Connect Four Multiplayer Game Client"
    )

    parser.add_argument(
        "-i",
        "--hostname",
        required=True,
        help="Server DNS hostname or IP address"
    )

    parser.add_argument(
        "-p",
        "--port",
        type=valid_port,
        required=True,
        help="Server port (1024-65535)"
    )

    return parser.parse_args()


# Send a message to the server.
def send_message(sock, message):
    """Serialize JSON and send a newline-delimited message."""
    data = json.dumps(message).encode("utf-8") + b"\n"
    sock.sendall(data)


# Receive a complete message from the server.
def receive_message(sock, buffer):
    """Extract one complete JSON message from the TCP stream."""
    while b"\n" not in buffer:
        data = sock.recv(BUFFER_SIZE)

        if not data:
            raise ConnectionError("Server closed the connection.")

        buffer.extend(data)

        if len(buffer) > MAX_MESSAGE_SIZE:
            raise ConnectionError("Incoming message is too large.")

    line, _, remaining = buffer.partition(b"\n")
    buffer[:] = remaining

    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConnectionError(
            "Received an invalid server message."
        ) from error

    if not isinstance(message, dict):
        raise ConnectionError("Received an invalid message format.")

    return message


# Check and display the Connect Four board.
def display_board(game_board):
    """Display the Connect Four board in the terminal."""
    if (
        not isinstance(game_board, list)
        or len(game_board) != ROWS
        or any(
            not isinstance(row, list)
            or len(row) != COLUMNS
            or any(
                isinstance(cell, bool)
                or cell not in (0, 1, 2)
                for cell in row
            )
            for row in game_board
        )
    ):
        raise ConnectionError("Received an invalid game board.")

    # Match each board value with the symbol shown to the player.
    symbols = {
        0: ".",
        1: "X",
        2: "O"
    }

    print("\n" + "=" * 29)
    print("          CONNECT FOUR")
    print("=" * 29)

    for row in game_board:
        print("| " + " | ".join(symbols[cell] for cell in row) + " |")

    print("-" * 29)
    print("  1   2   3   4   5   6   7")
    print("=" * 29)
    print("X = Player 1")
    print("O = Player 2")
    print(". = Empty")


# Ask the player to choose a column.
def prompt_move(sock, player_id):
    """Ask the active player to select a column."""
    while True:
        try:
            choice = input(
                "\nYour Turn! Enter a column (1-7) or Q to quit: "
            ).strip()
        except EOFError:
            choice = "q"

        if choice.lower() == "q":
            return False

        try:
            column = int(choice)
        except ValueError:
            print("Please enter a number between 1 and 7.")
            continue

        if not 1 <= column <= COLUMNS:
            print("Invalid column. Choose a number between 1 and 7.")
            continue

        # Send the selected column to the server (using a zero-based number).
        send_message(sock, {
            "message": "MOVE",
            "player_id": player_id,
            "column": column - 1
        })

        return True


# Handle messages from the server while the game is running.
def run_client(sock, player_id):
    """Receive server messages and manage player interaction."""
    buffer = bytearray()
    role = None
    active_player = None

    print("\nConnected to the game server.")
    print("Waiting for the game to begin...")

    while True:
        message = receive_message(sock, buffer)
        message_type = message.get("message")

        if message_type == "LOBBY_WAIT":
            print("\nWaiting for Player 2 to connect...")

        elif message_type == "GAME_START":
            role = message.get("role")

            if role not in ("PLAYER_1", "PLAYER_2"):
                raise ConnectionError("Invalid player role received.")

            print("\n" + "=" * 35)
            print("          GAME STARTED!")
            print("=" * 35)
            print(f"Your player name: {message['player_id']}")
            print(f"Your role: {role}")
            print(f"Opponent: {message['opponent_id']}")
            print(f"Starting player: {message['starting_player']}")

            if role == "PLAYER_1":
                print("You are X (Player 1).")
            else:
                print("You are O (Player 2).")

        elif message_type == "STATE_UPDATE":
            game_board = message.get("board")
            active_player = message.get("active_player")

            if active_player not in (
                "PLAYER_1",
                "PLAYER_2",
                None
            ):
                raise ConnectionError("Invalid active player received.")

            display_board(game_board)

            # A None active player means the game has ended.
            if active_player is None:
                print("\nThe game has ended.")
                continue

            if active_player == role:
                print("\nYOUR TURN")

                if not prompt_move(sock, player_id):
                    return
            else:
                print("\nWaiting for your opponent...")

        elif message_type == "ERROR":
            error = message.get("error", "UNKNOWN_ERROR")

            print(f"\n[ERROR] {error}")

            if (
                active_player == role
                and error in ("COLUMN_FULL", "INVALID_COLUMN")
            ):
                print("Please select another column.")

                if not prompt_move(sock, player_id):
                    return

        elif message_type == "GAME_OVER":
            result = message.get("result")
            winner = message.get("winner")

            print("\n" + "=" * 35)
            print("             GAME OVER")
            print("=" * 35)

            if result == "WIN":
                if winner == player_id:
                    print("Congratulations! YOU WON!")
                else:
                    print(f"{winner} won the game.")

            elif result == "DRAW":
                print("The game ended in a draw!")

            elif result == "FORFEIT":
                if winner == player_id:
                    print("Your opponent disconnected.")
                    print("YOU WIN BY FORFEIT!")
                else:
                    print("You disconnected from the game.")

            else:
                print("The game ended with an unknown result.")

            return

        else:
            print(f"[ERROR] Unknown server message: {message_type}")


# Connect to the server and start the client.
def main():
    """Start the client application."""
    args = parse_arguments()

    # Find the server IP address using its hostname.
    try:
        server_ip = socket.gethostbyname(args.hostname)

    except socket.gaierror:
        print(
            f"[ERROR] Unable to resolve DNS hostname '{args.hostname}'."
        )
        print(
            "Please check your Cisco router DNS configuration "
            "('ip dns server' / 'ip host') or verify domain spelling."
        )
        sys.exit(1)

    print(f"Resolved server hostname to: {server_ip}")

    sock = socket.socket(
        socket.AF_INET,
        socket.SOCK_STREAM
    )

    player_id = None
    connected = False

    try:
        sock.connect((server_ip, args.port))
        connected = True

        print("Connected to the game server.")

        player_id = input("Enter your player name: ").strip()

        if not player_id:
            player_id = "Player"

        if len(player_id) > 32:
            print("[ERROR] Player name must be 32 characters or fewer.")
            return

        # Tell the server that this player is joining.
        send_message(sock, {
            "message": "CONNECT",
            "player_id": player_id
        })

        run_client(sock, player_id)

    except KeyboardInterrupt:
        print("\nLeaving the game...")

    except (ConnectionError, OSError) as error:
        print(f"\n[ERROR] Connection problem: {error}")

    finally:
        # Notify the server when the client exits.
        if connected and player_id:
            try:
                send_message(sock, {
                    "message": "DISCONNECT",
                    "player_id": player_id
                })
            except OSError:
                pass

        sock.close()
        print("Client disconnected.")


if __name__ == "__main__":
    main()
