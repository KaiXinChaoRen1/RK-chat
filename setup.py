from setuptools import find_packages, setup


setup(
    name="rk-chat",
    version="0.1.0",
    packages=find_packages(),
    install_requires=[
        "textual>=0.58,<1.0",
        "httpx>=0.27,<1.0",
        "PyYAML>=6.0,<7.0",
    ],
    entry_points={
        "console_scripts": [
            "chat=tui_llm_chat.main:main",
        ],
    },
    python_requires=">=3.12",
)
