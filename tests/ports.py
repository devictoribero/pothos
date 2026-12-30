import random
import socket

RANGE = (20000, 32000)  # below the ports Linux (from 32768) and macOS (from 49152) give to outgoing connections
RESERVED = []


def free_port():
    """A port for a server the test starts in a moment, which no other test gets: they run in parallel, and one the system
    picks (port 0) can be given to two of them before either server has it. The reservation is a UDP socket on the same
    number, kept until this process ends. It does not get in the way of the server, which uses TCP."""
    while True:
        port = random.randrange(*RANGE)
        reservation = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            reservation.bind(("127.0.0.1", port))
            with socket.socket() as server:
                server.bind(("127.0.0.1", port))
        except OSError:
            reservation.close()
            continue
        RESERVED.append(reservation)
        return port
