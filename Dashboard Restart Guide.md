Step 1

Open the project in VS Code



Step 2

Start the Flask Server(Open Terminal in VS Code and run (python app.py))

Expected outcome;

&#x09;Running on http://127.0.0.1:5000

&#x09;Debugger is active!

**Note!!**

**Leave this open, if closed the server also dies!**



Step 3

Open the dashboard(http://127.0.0.1:5000)



Step 4

Start the agent on the test machine

Open power shell as admin and run the following script: "Set-ExecutionPolicy -ExecutionPolicy Bypass -Scope Process" followed by "cd "C:\\Users\\jasons\\OneDrive - Botswana Accountancy College (1)\\Business Intelligence Projects\\bac-lab-monitor\\agent"



.\\BACLabAgent.ps1 -ServerUrl "http://127.0.0.1:5000" -LabName "TestLab""



You're good to goooooooo!

