"""离线回归：python -m unittest dev_tools.test_fenek（私有知识库截图可选）。"""

import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2

import gui
from module.exception import GamePageUnknownError, TaskNotImplemented
from module.fenek.assets import FENEK_CHECK, PUZZLE_EXIT_ONLY, PUZZLE_NEXT
from module.fenek.fenek import FenekPuzzle

SHOTS = Path('kb/screenshots')


class FenekTests(unittest.TestCase):
    def setUp(self):
        self.device = Mock()
        self.task = FenekPuzzle(None, self.device)

    @patch('gui.subprocess.Popen')
    @patch('gui.read_runtime', return_value={})
    @patch('gui.SCHEDULER', None)
    def test_launch_once(self, runtime, popen):
        popen.return_value.poll.return_value = None
        self.assertFalse(gui.start_scheduler(fenek_only=True))
        self.assertTrue(gui.start_scheduler(fenek_only=True))
        popen.assert_called_once()
        cmd = popen.call_args.args[0]
        self.assertEqual(cmd[-2:], ['--task', 'FenekPuzzle'])
        self.assertNotIn('--loop', cmd)

    @patch('gui.send_command')
    @patch('gui.read_runtime')
    def test_queue_rejects_single_task(self, runtime, send):
        single = Mock(args=['python', 'zjcs.py', '--task', 'FenekPuzzle'])
        single.poll.return_value = None
        with patch('gui.SCHEDULER', single):
            runtime.return_value = {}
            self.assertTrue(gui.queue_task('GeneralShop')[0])
        with patch('gui.SCHEDULER', None):
            runtime.return_value = {'alive': True, 'mode': 'task'}
            self.assertTrue(gui.queue_task('GeneralShop')[0])
            send.assert_not_called()
            runtime.return_value = {'alive': True, 'mode': 'loop'}
            self.assertEqual(gui.queue_task('GeneralShop'), ('', False))
            send.assert_called_once_with(gui.CONFIG_NAME, {'action': 'run_now', 'task': 'GeneralShop'})

    @patch('module.fenek.fenek.time.sleep')
    def test_settlement(self, sleep):
        task = self.task
        task.enter_current_level = Mock(return_value=True)
        task.solve_level = Mock(return_value=True)
        task.click_until = Mock()
        task.wait_until_appear = Mock(return_value=True)
        task.wait_any = Mock(side_effect=[PUZZLE_NEXT, PUZZLE_EXIT_ONLY, None])
        self.assertEqual(task.play_levels(), 2)
        task.click_until.assert_called_once()
        with self.assertRaises(GamePageUnknownError):
            task.play_levels()
        task.wait_until_appear.return_value = False
        self.assertIsNone(task.play_levels())

    @patch('module.fenek.fenek.time.sleep')
    def test_return_to_list_after_reward(self, sleep):
        task = self.task
        task.enter_current_level = Mock(side_effect=[True, True, False])
        task.solve_level = Mock(return_value=True)
        task.wait_until_appear = Mock(return_value=True)
        task.wait_any = Mock(return_value=FENEK_CHECK)
        self.assertEqual(task.play_levels(), 2)
        self.device.click.assert_not_called()

    def test_unknown(self):
        self.task.detect_game = Mock(return_value=None)
        self.task.appear = Mock(return_value=False)
        with self.assertRaises(TaskNotImplemented):
            self.task.solve_level()
        self.device.click.assert_not_called()

    def load(self, number):
        path = next(SHOTS.glob(f'{number}_*.jpg'))
        self.device.image = cv2.resize(cv2.imread(str(path)), (720, 1280))[:, :, ::-1]

    @unittest.skipUnless(SHOTS.exists(), '需要本地知识库')
    def test_mixed_games(self):
        for number, expected in [
            (212, 'yinfu'),
            (255, 'shibei'),
            (220, 'shiban'),
            (250, 'huilu'),
            (217, 'yuansu'),
            (242, 'soko'),
            (221, 'shiban'),
            (216, 'success'),
            (210, None),
            (211, None),
            (241, None),
            (262, None),
        ]:
            with self.subTest(number=number):
                self.load(number)
                self.assertEqual(self.task.game_on_screen(), expected)

    @unittest.skipUnless(SHOTS.exists(), '需要本地知识库')
    @patch('module.fenek.fenek.time.sleep')
    def test_scroll_and_verify(self, sleep):
        frames = iter([262, '211b'])
        self.device.screenshot.side_effect = lambda: self.load(next(frames))
        self.assertTrue(self.task.enter_current_level())
        self.device.swipe.assert_called_once()
        self.device.click.assert_called_once()
        self.device.screenshot.side_effect = None
        self.load(262)
        self.assertFalse(self.task.enter_current_level())
        self.device.image[875:1170] = 0
        with self.assertRaises(GamePageUnknownError):
            self.task.enter_current_level()
        self.device.click.assert_called_once()

    @unittest.skipUnless(SHOTS.exists(), '需要本地知识库')
    @patch('module.fenek.fenek.time.sleep')
    def test_home_then_event(self, sleep):
        # 从商店、活动列表、关卡和退出确认框开始，先回到家园，再打开活动。
        for start in (135, 211, 212, 226):
            with self.subTest(start=start):
                self.setUp()
                self.load(start)
                screens = {
                    'BACK_ARROW': {135: '01', 211: 210, 210: '01', 212: 226},
                    'LEAVE_CONFIRM_OK': {226: 211},
                    'EVENT_ENTRY': {'01': 240},
                    'EVENT_FENEK': {240: 241},
                }
                current = start

                def click(button, screens=screens):
                    nonlocal current
                    current = screens[str(button)][current]
                    self.load(current)

                self.device.click.side_effect = click
                self.assertEqual(self.task.goto_list(), 'list')
                self.assertEqual(current, 241)

    def test_six_columns_touching_edge(self):
        from module.fenek.fenek import ShibanSolver

        solver = ShibanSolver(self.task)
        solver.drag = Mock()
        solver.board_box = Mock(
            side_effect=[
                (-7, 167, 610, 784, False, False, False, False),
                (51, 167, 668, 784, False, False, False, False),
            ]
        )
        self.assertTrue(solver.pan())
        solver.drag.assert_called_once_with(58, 0)

    def test_cannon_paths(self):
        from module.fenek.cannon import (
            CANNON_DOWN,
            CANNON_GOAL,
            CANNON_ROCK,
            CANNON_THORN,
            FIRE_LEFT,
            FIRE_UP,
            routes,
        )

        # 发射器四边封闭，另一个发射器先烧开南侧的藤蔓，才能向左发射再向下转。
        board = {
            (0, 0): FIRE_LEFT,
            (0, 1): CANNON_THORN,
            (-1, 0): CANNON_DOWN,
            (0, -1): CANNON_ROCK,
            (1, 0): CANNON_ROCK,
            (0, 3): FIRE_UP,
            (-1, 2): CANNON_GOAL,
        }
        self.assertEqual([r[-1] for r in routes(board)], [(0, 1)])
        del board[0, 1]
        self.assertEqual(list(routes(board)), [(False, 0, 2, {(0, 0): None, (-1, 0): 2}, (-1, 2))])
        board[-1, 1] = CANNON_ROCK
        self.assertFalse(list(routes(board)))

    def test_chest_disappeared(self):
        from module.fenek.fenek import ChestResultUnknown, open_chest

        self.task.find = Mock(side_effect=[True, False])
        self.task.wait_until_appear = Mock(return_value=False)
        self.task.appear = Mock(return_value=False)
        with self.assertRaises(ChestResultUnknown):
            open_chest(self.task, (0, 100, 720, 995))
        self.device.click.assert_called_once()

    @unittest.skipUnless((SHOTS / '263_炮台谜题1.png').exists(), '需要第三期截图')
    def test_cannon_frames(self):
        from module.fenek.cannon import CANNON_GOAL, FIRE_LEFT, FIRE_RIGHT, CannonSolver

        for number in (263, 264, 265, 267):
            self.device.image = cv2.imread(str(next(SHOTS.glob(f'{number}_*.png'))))[:, :, ::-1]
            self.assertEqual(self.task.game_on_screen(), 'cannon')
            if number == 265:
                objects = CannonSolver(self.task).scan().values()
                self.assertIn(FIRE_RIGHT, objects)
                self.assertIn(FIRE_LEFT, objects)
            if number == 263:
                self.assertIn(CANNON_GOAL, CannonSolver(self.task).scan().values())
