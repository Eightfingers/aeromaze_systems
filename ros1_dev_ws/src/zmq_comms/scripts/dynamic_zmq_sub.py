#!/usr/bin/env python3

# Listens to ROS odom messages over ZMQ from other drones and republish it locally in ROS 
# PARAMETERS ARE CONFIGURED USING ENV VARIABLES FOR EASY DOCKER USAGE INSTEAD OF ROS LAUNCH FILES (?)

import zmq
import rospy
from nav_msgs.msg import Odometry
from geometry_msgs.msg import PoseStamped
from std_msgs.msg import Bool, String
from typing import List
import os, sys
import threading
import time

class ZMQCommsClient():

    def __init__(self):
        rospy.init_node('other_drone_odometry', anonymous=True)
        rospy.on_shutdown(self.shutdown_node)

        # Variables
        self.num_drones = int(os.environ['NUM_DRONES'])
        self.agent_id = int(os.environ['AGENT_ID'])
        self.str_start_ip = os.environ['START_IP']
        self.ground_station_ip = os.environ['GROUND_STATION_IP']

        self.goal_port = os.environ['GOAL_PORT']
        self.odom_port = os.environ['ODOM_PORT']
        self.detection_port = os.environ['DETECTION_PORT']
        self.health_port = os.environ['HEALTH_PORT']

        print("Loading configuration from environment variables...")
        try:
            self.num_drones = int(os.environ['NUM_DRONES'])
            self.agent_id = int(os.environ['AGENT_ID'])
            self.str_start_ip = os.environ['START_IP']
            self.ground_station_ip = os.environ['GROUND_STATION_IP']
        except KeyError as e:
            # This triggers if a variable is MISSING
            print(f"CRITICAL: Environment variable {e} is not set!")
            sys.exit(1)
        except ValueError as e:
            # This triggers if int() conversion FAILS (e.g., NUM_DRONES="abc")
            print(f"CRITICAL: Environment variable has invalid type: {e}")
            sys.exit(1)

        self.global_polling = True
        self.validate_ipv4_address(self.str_start_ip)
        self.num_pub_sub_pairs = int(self.num_drones)
        parts = self.str_start_ip.split('.')
        self.start_ip_fourth_octet = int(parts[3])
        self.str_first_second_third_octet = parts[0] + "." + parts[1] + "." + parts[2] + "."

        # ROS goal setpoint topics
        self.move_bool_pub = rospy.Publisher("/move_base_simple/goal_bool", Bool, queue_size=10)
        self.goal_pose_pub = rospy.Publisher("/move_base_simple/goal", PoseStamped, queue_size=10)
        self.take_off_pub = rospy.Publisher("/drone_self/state", String, queue_size=10)
        
        # Initialize the other agent ros publishers
        self.pub_odom_lists: List[rospy.Publisher] = []
        self.pub_pose_lists: List[rospy.Publisher] = []
        self.pub_offset_lists: List[rospy.Publisher] = []
        for i in range(self.num_pub_sub_pairs):
            if i >= 9: # Formatting stuff
                odom_pub = rospy.Publisher(f"/agent0{i+1}/global_position/odom", Odometry, queue_size=10)
                pose_pub = rospy.Publisher(f"/agent0{i+1}/global_position/pose", PoseStamped, queue_size=10)
                offset_pub = rospy.Publisher(f"/agent0{i+1}/takeoff_offset", PoseStamped, queue_size=10, latch=True)
                print(f"Created publishers for /agent0{i+1}")
                self.pub_odom_lists.append(odom_pub)
                self.pub_pose_lists.append(pose_pub)
                self.pub_offset_lists.append(offset_pub)
            else:
                odom_pub = rospy.Publisher(f"/agent00{i+1}/global_position/odom", Odometry, queue_size=10)
                pose_pub = rospy.Publisher(f"/agent00{i+1}/global_position/pose", PoseStamped, queue_size=10)
                offset_pub = rospy.Publisher(f"/agent00{i+1}/takeoff_offset", PoseStamped, queue_size=10)
                print(f"Created publishers for /agent00{i+1} ")
                self.pub_odom_lists.append(odom_pub)
                self.pub_pose_lists.append(pose_pub)
                self.pub_offset_lists.append(offset_pub)

        # Init ZMQ
        self.zmq_sockets_map = {}
        self.context = zmq.Context()
        self.poller = zmq.Poller()
        #  Connect to Central Computer for goal poses and network health status
        self.goal_sub_socket = self.context.socket(zmq.SUB)
        self.central_computer_address = "tcp://{}:{}".format(self.ground_station_ip, self.goal_port)
        print("Listening to central computer at: " + self.central_computer_address)
        self.goal_sub_socket.connect(self.central_computer_address)
        self.goal_sub_socket.setsockopt_string(zmq.SUBSCRIBE, "GoalPose")
        self.zmq_sockets_map[self.goal_sub_socket] = 1000 # The goal publisher key-value pair dictionary! used later on to identify which socket is being polled in
        self.poller.register(self.goal_sub_socket, zmq.POLLIN)

        self.network_health_socket = self.context.socket(zmq.ROUTER)
        self.network_health_socket.bind("tcp://*:{}".format(self.health_port))
        self.zmq_sockets_map[self.network_health_socket] = 1001 # the network health key-value pair dictionary!
        self.poller.register(self.network_health_socket, zmq.POLLIN)

        # Connect to other Agent sockets
        for i in range(self.num_pub_sub_pairs):
            # Establish SUB sockets
            str_current_ip = self.str_first_second_third_octet + str(self.start_ip_fourth_octet + i)
            agent_sub_socket = self.context.socket(zmq.SUB)
            agent_sub_socket.setsockopt(zmq.LINGER, 0)
            agent_sub_socket.setsockopt_string(zmq.SUBSCRIBE, f"Odometry")
            agent_sub_socket.setsockopt_string(zmq.SUBSCRIBE, f"Offset")
            agent_sub_socket.connect(f"tcp://{str_current_ip}:{self.odom_port}")
            self.zmq_sockets_map[agent_sub_socket] = i
            self.poller.register(agent_sub_socket, zmq.POLLIN)
            print(f"ZMQ sub socket for tcp://{str_current_ip}:5555 is established")


    def delayed_publish(self, msg):
        time.sleep(1)
        if msg.data == "2":
            print("Taking off!!")
            self.move_bool_pub.publish(True)
        elif msg.data == "6":
            print("Landing")
        self.take_off_pub.publish(msg.data)

    def validate_ipv4_address(self, ip_address: str):
        parts = ip_address.split('.')
        if len(parts) != 4:
            raise ValueError("Invalid IPv4 address: must contain exactly four octets.")
        for part in parts:
            if not part.isdigit():
                raise ValueError(f"Invalid octet detected! '{part}': must be numeric.")
            value = int(part)
            if not (0 <= value <= 255):
                raise ValueError(f"Invalid octet detected! '{part}': must be in range 0–255.")

    def run_poller(self):
        while self.global_polling:
            # Check for any data in sockets.
            socks = dict(self.poller.poll(timeout=10))
            for sock, event in socks.items():
                # Obtain the index of ZMQ socket that has a new data 
                agent_index = self.zmq_sockets_map[sock]
                # print("POLLIN")
                # should be the rest of the topics
                if event & zmq.POLLIN:
                    try:
                        msg_in = sock.recv_multipart()
                        if len(msg_in) == 2: # Pub sub data
                            topic, serialized_data = msg_in
                            # time_taken = rospy.Time.now() - pose_deserialized_msg.header.stamp
                            if topic == b'Odometry':
                                pose_deserialized_msg = PoseStamped()
                                pose_deserialized_msg.deserialize(serialized_data)
                                odometry_msg = Odometry()
                                odometry_msg.header = pose_deserialized_msg.header
                                odometry_msg.pose.pose = pose_deserialized_msg.pose

                                self.pub_pose_lists[agent_index].publish(pose_deserialized_msg)
                                self.pub_odom_lists[agent_index].publish(odometry_msg)
                            elif topic == b'Offset':
                                pose_deserialized_msg = PoseStamped()
                                pose_deserialized_msg.deserialize(serialized_data)
                                self.pub_offset_lists[agent_index].publish(pose_deserialized_msg)

                            elif topic == b'GoalPose':
                                agent_state_msg = String()
                                agent_state_msg.deserialize(serialized_data)
                                threading.Thread(target=self.delayed_publish(agent_state_msg), daemon=True).start()

                        elif len(msg_in) == 3: # Router Dealer Data
                            identity, topic, serialized_data = msg_in
                            if topic == b"NetworkHealth":
                                print(f"Received from {identity.decode()}: {topic.decode()} -> {serialized_data.decode()}")
                                binary_str = f"agent_{self.agent_id}".encode('utf-8')
                                print("Sending back Acknowledgement..")
                                sock.send_multipart([identity, b"NetworkHealth", binary_str])

                    except zmq.ZMQError as e:
                        print("Recv error:", e)

    def shutdown_node(self):
        self.global_polling = False
        rospy.loginfo("Exiting!!!!")

if __name__ == '__main__':
    zmq_node = ZMQCommsClient()
    zmq_node.run_poller()
