@echo off

call conda activate
call conda activate lampyr
call conda env update --name lampyr --f https://raw.githubusercontent.com/mxwllmadden/Lampyr/main/lampyr.yaml --prune
pip uninstall lampyr -y
pip install --no-deps "git+https://github.com/mxwllmadden/Lampyr.git@main"
lampyr go
cmd /k