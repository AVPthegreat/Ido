import pygame


class Player(pygame.sprite.Sprite):
    def __init__(self) -> None:
        super().__init__()
        self.points = 0
        self.lives = 3
        self.state: dict[str, int] = {}

    def collect(self, coin: pygame.sprite.Sprite) -> None:
        coin.kill()
        self.points += 10
        self.state.update(points=self.points)


def frame(screen, player: Player) -> None:
    screen.fill((0, 0, 0))
    pygame.display.update()
